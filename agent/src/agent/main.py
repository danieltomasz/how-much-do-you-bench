"""Gemma engineering agent for the Harbor submission adapter."""

import argparse
import json
import os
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
    for turn in range(args.max_turns):
        left = deadline - time.monotonic()
        if left < 6:
            break
        options = {}
        if left > 100 and (turn < 2 or not last_ok or messages[-1]['role'] == 'user'):
            options['reasoning_effort'] = 'high'
        try:
            response = client.chat.completions.create(
                model=args.model, messages=context(messages), tools=TOOLS, parallel_tool_calls=False,
                temperature=0.15, max_tokens=4800 if errors else 6200, timeout=min(155, left), **options)
        except (APIConnectionError, APIStatusError) as exc:
            errors += 1
            status = getattr(exc, 'status_code', None)
            print('gateway error', type(exc).__name__, status, flush=True)
            if errors > 3 or status in (400, 401, 403, 404, 422):
                raise
            time.sleep(2 ** errors)
            continue
        errors = 0
        msg = response.choices[0].message
        print(f'turn={turn} remaining={int(deadline-time.monotonic())} usage={response.usage}', flush=True)
        messages.append(msg.model_dump(exclude_none=True, include={'role','content','tool_calls','reasoning_content'}))
        record(messages)
        if not msg.tool_calls:
            if (not last_ok or not commands or not msg.content) and nudges < 2:
                messages.append({'role': 'user', 'content': 'Use bash now to complete the changes and verify with a successful command.'})
                nudges += 1
                continue
            # A zero exit is insufficient when only one path was exercised.
            if not reviewed and left > 105 and turn < args.max_turns - 3 and last_ok:
                reviewed = True
                messages.append({'role': 'user', 'content': (
                    'Final independent check: compare each requirement with files and results. '
                    'Identify the most likely missed case (secondary entry point, implicit rule, '
                    'live state drift, boundary or alternate input). Use one focused bash assertion '
                    'or comparison to test it safely. Preserve working code unless evidence shows '
                    'a defect. Fix any issue, then finish immediately.')})
                continue
            print(msg.content, flush=True)
            return 0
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
                    output = run(cmd, timeout=max(1, min(110, deadline - time.monotonic())))
                commands.append(cmd)
            last_ok = output.startswith('exit=0\n')
            left = int(deadline - time.monotonic())
            if left < 95 or turn >= args.max_turns - 3:
                output += f'\nTime low ({left}s). Apply final fixes and run required commands NOW.'
            elif turn == 2:
                output += '\nCheck the requested deliverables. If still exploring, implement now.'
            print(output, flush=True)
            messages.append({'role': 'tool', 'tool_call_id': call.id, 'content': output})
            record(messages)
    print('Agent budget exhausted', flush=True)
    return 0


if __name__ == '__main__':
    raise SystemExit(main())
