"""Gemma engineering agent for the Harbor submission adapter."""

import argparse
import json
import os
import re
import time
from pathlib import Path

from openai import APIConnectionError, APIStatusError, OpenAI

from .guidance import prompt
from .workspace import clip, run, snapshot

TOOLS = [{
    'type': 'function',
    'function': {
        'name': 'bash',
        'description': 'Execute a multiline bash script in /app. Combine edits and validation in one call.',
        'parameters': {
            'type': 'object',
            'properties': {'command': {'type': 'string'}},
            'required': ['command'],
        },
    },
}]


def record(messages):
    if path := os.environ.get('TRAJECTORY_PATH'):
        target = Path(path)
        target.parent.mkdir(parents=True, exist_ok=True)
        tmp = target.with_suffix('.tmp')
        tmp.write_text(json.dumps({'messages': messages, 'tools': TOOLS}))
        tmp.replace(target)


def context(messages):
    # Retain exact recent state and tool IDs while reducing old output.
    result = []
    for i, message in enumerate(messages):
        current = message.copy()
        current.pop('reasoning_content', None)
        if i < len(messages) - 5 and message['role'] == 'tool':
            current['content'] = clip(message['content'], 950)
        result.append(current)
    return result


def is_check(command):
    """Reject common discovery commands and successful writes as proof."""
    return bool(re.search(
        r'\b(assert\w*|pytest|unittest|diff|cmp|test|validate|verify|build|plan|check|'
        r'curl|sha256sum|md5sum|exceptAll|assert_frame_equal|raise AssertionError)\b|'
        r'\[\[? |\b(kubectl|docker|tofu|terraform|dbt|make|ssh|duckdb)\b(?!\s+(?:version|help)\b)|'
        r'\bgit (?:fsck|rev-list|grep|diff|ls-files|check-ignore)\b|'
        r'\b(?:python[0-9.]*|bash|sh)\s+(?:-m\s+)?[\w./-]+\.(?:py|sh)\b|'
        r'\bgrep\s+-\w*q|\bwc\s+-l|\./[\w-]+(?:\s|$)', command))


def review_request(instruction, original, messages, commands):
    """Re-read the result without the solver's conclusions or stale tool history."""
    try:
        current = snapshot(instruction, budget=16000)
    except (OSError, ValueError, RuntimeError) as exc:
        current = f'Workspace refresh failed ({type(exc).__name__}). Inspect current files directly.'
    recent = [m['content'] for m in messages if m['role'] == 'tool'][-3:]
    summary = '\n'.join(clip(cmd, 400) for cmd in commands[-3:])
    evidence = '\n'.join(clip(out, 700) for out in recent)
    return (
        'Independently review and finish this existing implementation. Original task:\n' + instruction +
        '\n\nCURRENT files and live state after implementation:\n' + current +
        '\n\nInitial state for comparison (partial):\n' + clip(original, 4300) +
        '\n\nRecent commands (partial):\n' + summary + '\nRecent results:\n' + evidence +
        '\n\nUse the ORIGINAL task as the contract. Check for an unaddressed requirement. '
        'Run a new bash verification against independent expectations. Choose a falsifiable case '
        'that the current implementation could get wrong, beyond the previous checks. '
        'Check artifacts, exact data, edge cases and constraints. Never repeat a destructive operation. '
        'Only edit if a concrete problem is found. Fix, retest, and finish immediately when correct. '
        + audit_focus(instruction))


def audit_focus(instruction):
    """Turn high-risk requirements into specific independent verification steps."""
    checks = [
        (r'kubectl|volume|kubernetes|pvc', 'Compare live objects with reapplied manifests, actual mounted data and capacity, not just requested size. Check persistence after restart.'),
        (r'git history|git repo|commits|repository', 'Check every relevant ref and reachable object for residual sensitive data without printing values. Confirm history and working files still satisfy the task.'),
        (r'build image|docker|container image', 'Measure final image against stated size budget and run as target user with real inputs. Audit final layers for unnecessary files.'),
        (r'time zone|timezone|local day|midnight|utc|backfill|wall.clock', 'Compute expected counts for a boundary crossing midnight or DST from source timestamps independently; compare reruns.'),
        (r'ledger|unit tests|test suite|write tests', 'Prove sensitivity with a temporary broken implementation or data mutation. Check a valid edge too. Preserve real source and run the actual test command.'),
        (r'revenue|warehouse|dbt|\.sql', 'Compare totals AND per-key counts with an independently computed raw baseline. Probe duplicates, unmatched and late records, refunds, historical changes.'),
        (r'polars|spark|performance|speed', 'Use the original function on a small adversarial fixture as an oracle. Compare schema, order, values, missing data and execution strategy.'),
        (r'normalize|survey|formats', 'Re-read the exceptions in docs. Assert exact normalized records from each distinct input format including ambiguous blanks and zeros.'),
    ]
    return ' '.join(text for pat, text in checks if re.search(pat, instruction, re.I))


def main():
    parser = argparse.ArgumentParser()
    parser.add_argument('--instruction', required=True)
    parser.add_argument('--model', default=os.environ.get('MODEL', 'gemma'))
    parser.add_argument('--max-turns', type=int, default=20)
    args = parser.parse_args()
    deadline = time.monotonic() + 395
    client = OpenAI(base_url=os.environ['GATEWAY_URL'], api_key=os.environ['GATEWAY_API_KEY'], max_retries=0)
    workspace = snapshot(args.instruction)
    messages = [
        {'role': 'system', 'content': prompt(args.instruction, workspace)},
        {'role': 'user', 'content': args.instruction + '\n\nInitial inspection of /app (before edits):\n' + workspace},
    ]
    record(messages)
    commands = []
    last_ok = False
    nudges = 0
    errors = 0
    reviewed = False
    review_start = None
    verified = False
    retry_short = False
    for turn in range(args.max_turns):
        left = deadline - time.monotonic()
        if left < 12:
            break
        options = {}
        if left > 85 and not retry_short and (turn < 4 or not last_ok or messages[-1]['role'] == 'user'):
            options['reasoning_effort'] = 'high'
        try:
            active = messages if review_start is None else [messages[0], *messages[review_start:]]
            response = client.chat.completions.create(
                model=args.model, messages=context(active), tools=TOOLS, parallel_tool_calls=False,
                temperature=0.15, max_tokens=4800 if errors else 7500, timeout=min(120, max(5, left - 22)), **options)
        except (APIConnectionError, APIStatusError) as exc:
            errors += 1
            status = getattr(exc, 'status_code', None)
            print('gateway error', type(exc).__name__, status, flush=True)
            if errors > 3 or status in (400, 401, 403, 404, 422):
                raise
            time.sleep(2 ** errors)
            continue
        errors = 0
        left = deadline - time.monotonic()
        retry_short = response.choices[0].finish_reason == 'length'
        if retry_short:
            messages.append({'role': 'user', 'content': 'Response truncated. Nothing executed. Split the implementation into smaller bash calls now.'})
            continue
        msg = response.choices[0].message
        print(f'turn={turn} remaining={int(deadline-time.monotonic())} usage={response.usage}', flush=True)
        messages.append(msg.model_dump(exclude_none=True, include={'role','content','tool_calls','reasoning_content'}))
        record(messages)
        if not msg.tool_calls:
            if (not last_ok or not commands or not msg.content or (reviewed and not verified)) and nudges < 3:
                messages.append({'role': 'user', 'content': 'A check is still missing or failed. Use bash to run the real task and assert concrete output values, invariants or live state. Reading files alone is insufficient.'})
                nudges += 1
                continue
            if not reviewed and left > 100 and turn < args.max_turns - 3 and last_ok:
                request = review_request(args.instruction, workspace, messages, commands)
                review_start = len(messages)
                messages.append({'role': 'user', 'content': request})
                record(messages)
                reviewed = True
                last_ok = verified = False
                nudges = 0
                continue
            print(msg.content, flush=True)
            return 0 if last_ok and verified else 1
        for call in msg.tool_calls:
            try:
                cmd = json.loads(call.function.arguments)['command']
                if not isinstance(cmd, str) or not cmd.strip() or '\x00' in cmd:
                    raise ValueError
            except (ValueError, KeyError, TypeError):
                output = 'Invalid arguments. Retry bash with one JSON string field named command. Split long scripts.'
            else:
                print(f'$ {cmd}', flush=True)
                if commands[-2:] == [cmd, cmd]:
                    output = 'Repeated identical command. Use a different approach or finish.'
                else:
                    output = run(cmd, timeout=max(1, min(95, deadline - time.monotonic() - 6)))
                commands.append(cmd)
            last_ok = output.startswith('exit=0\n')
            verified = last_ok and bool(commands) and is_check(commands[-1])
            left = int(deadline - time.monotonic())
            output += f'\nRemaining: {left}s and {args.max_turns - turn - 1} calls.'
            if left < 95 or turn >= args.max_turns - 3:
                output += f'\nTime low ({left}s). Apply final fixes and run required commands NOW.'
            elif reviewed and not verified:
                output += '\nUse an explicit assertion, diff, test, or executable validation on the result.'
            elif turn == 2:
                output += '\nCheck the requested deliverables. If still exploring, implement now.'
            print(output, flush=True)
            messages.append({'role': 'tool', 'tool_call_id': call.id, 'content': output})
            record(messages)
    print('Agent budget exhausted', flush=True)
    return 0 if verified else 1


if __name__ == '__main__':
    raise SystemExit(main())
