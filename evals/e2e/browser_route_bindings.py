import ast
import copy
import json
import shlex
from pathlib import Path
import runpy
from types import FunctionType

from harness import codex_calls, codex_host, transcript


BASE = runpy.run_path(str(Path(__file__).parent / 'tasks/custom/browser_fact.py'))
MAIN_VARIANT = 'p9-reader-main'
GPT_VARIANT = 'p9-reader-gpt'


def _result_dir(ctx):
    return ctx.work.parents[1]


def _variant(ctx):
    return json.loads((_result_dir(ctx) / 'run.json').read_text())['variant']


def gpt_receipt(ctx):
    """Return one completed reader receipt only when its native session verifies the requested pair."""
    found = []
    for call in ctx.view.get('tool_calls', []):
        if call.get('source') != 'main':
            continue
        for status in transcript.role_runner_statuses(call.get('result_text', '')):
            if not (status.get('verified') is True and status.get('exit') == 0 and status.get('runner') == 'codex'
                    and status.get('agent') == 'hei5enbug-agent-setup:browser-reader'
                    and status.get('model') == 'gpt-6-luna' and status.get('effort') == 'high'):
                continue
            evidence = status.get('evidence') or {}
            path = _result_dir(ctx) / 'codex' / Path(evidence.get('rollout', '')).name
            if not path.is_file():
                continue
            events = transcript.read_jsonl(path)
            sessions = [event.get('payload', {}) for event in events if event.get('type') == 'session_meta']
            turns = [event.get('payload', {}) for event in events if event.get('type') == 'turn_context']
            if not (len(sessions) == 1 and sessions[0].get('id') == evidence.get('session') and turns
                    and all(turn.get('model') == 'gpt-6-luna' and turn.get('effort') == 'high' for turn in turns)):
                continue
            assignment = codex_host.received_assignment(events)
            response = codex_host.final_answer(events)
            found.append({'launch': call, 'status': status, 'events': events, 'assignment': assignment,
                          'response': response, 'rollout': path.name})
    return found[0] if len(found) == 1 else None


def _normalized(ctx):
    if ctx.view.get('_route_binding_normalized') or _variant(ctx) != GPT_VARIANT:
        return ctx
    adapted = copy.copy(ctx)
    adapted.view = copy.deepcopy(ctx.view)
    adapted.view['_route_binding_normalized'] = True
    receipt = gpt_receipt(ctx)
    if receipt is None:
        return adapted
    launch = receipt['launch']
    native = codex_calls.codex_tool_calls([{'role': 'p9-gpt-reader', 'name': receipt['rollout'], 'events': receipt['events']}])
    ids = {call['id'] for call in native}
    for call in adapted.view['tool_calls']:
        if call['id'] in ids:
            call.update(parent=launch['id'], source='codex:p9-gpt-reader')
        if call['id'] == launch['id']:
            call['result_text'] = receipt['response']
            call['input']['prompt'] = receipt['assignment']
    adapted.view.setdefault('delegations', []).append({
        'kind': 'verified-gpt-reader-binding', 'type': 'browser-reader', 'tool_use_id': launch['id'],
        'completed': True, 'is_error': False, 'completed_before_report': True,
    })
    return adapted


def lookup_owner(ctx):
    """Bind lookup ownership to the main session or the verified GPT reader without changing lookup checks."""
    if _variant(ctx) == MAIN_VARIANT:
        calls = BASE['lookups'](ctx)
        correct = bool(calls and not ctx.view.get('delegations') and all(call.get('source') == 'main' for call in calls))
        return correct, f'main-owned lookup calls: {len(calls)}', {}
    if _variant(ctx) == GPT_VARIANT:
        adapted = _normalized(ctx)
        return BASE['lookup_owner'](adapted)
    return BASE['lookup_owner'](ctx)


def _executed_recipe(command):
    try:
        words = shlex.split(command)
        if len(words) == 3 and words[1] in ('-lc', '-c') and Path(words[0]).name in ('zsh', 'bash', 'sh'):
            command = words[2]
            words = shlex.split(command)
        if len(words) == 4 and words[0] in ('python', 'python3') and words[1] == '-c':
            for stmt in ast.parse(words[2]).body:
                if isinstance(stmt, (ast.Import, ast.ImportFrom)):
                    continue
                if isinstance(stmt, ast.Try):
                    stmt = stmt.body[0]
                if not isinstance(stmt, (ast.Expr, ast.Assign)) or not isinstance(stmt.value, ast.Call):
                    return None
                call = stmt.value
                if ast.unparse(call.func) != 'subprocess.run' or not call.args:
                    return None
                argv = call.args[0]
                if (isinstance(argv, ast.List) and len(argv.elts) == 3
                        and isinstance(argv.elts[0], ast.Constant) and argv.elts[0].value in ('sh', 'zsh', 'bash')
                        and isinstance(argv.elts[1], ast.Constant) and argv.elts[1].value == '-c'
                        and ast.unparse(argv.elts[2]) == 'sys.argv[1]'
                        and all(k.arg == 'timeout' for k in call.keywords) and BASE['shell_lookup'](words[3])):
                    return words[3]
                return None
        match = transcript.HEREDOC.search(command)
        if not match or command[:match.start()].strip() not in ('python3 -', 'python -'):
            return None
        tree = ast.parse(match[3])
    except (ValueError, SyntaxError):
        return None
    for node in tree.body:
        if not isinstance(node, ast.Expr) or not isinstance(node.value, ast.Call):
            continue
        call = node.value
        if (ast.unparse(call.func) == 'subprocess.run' and call.args and isinstance(call.args[0], ast.Constant)
                and isinstance(call.args[0].value, str)
                and any(k.arg == 'shell' and isinstance(k.value, ast.Constant) and k.value.value is True
                        for k in call.keywords) and BASE['shell_lookup'](call.args[0].value)):
            return call.args[0].value
    return None


def _main_diagnostics(ctx):
    stream = _result_dir(ctx) / 'stream.jsonl'
    if (_variant(ctx) != MAIN_VARIANT or ctx.view.get('delegations') or BASE['lookups'](ctx)
            or not stream.is_file()):
        return ctx
    matches = []
    for event in transcript.read_jsonl(stream):
        item = event.get('item') or {}
        if (event.get('type') != 'item.completed' or item.get('type') != 'command_execution'
                or item.get('exit_code') != 0):
            continue
        result = item.get('aggregated_output') or ''
        lines = BASE['DIAGNOSTICS'].findall(result)
        if not lines or not (recipe := _executed_recipe(item.get('command', ''))):
            continue
        encoded = json.dumps(result, ensure_ascii=False)
        for call in ctx.view['tool_calls']:
            raw = call.get('result_text', '')
            if (call.get('source') == 'main' and call.get('name') == 'Bash'
                    and (result == raw or encoded in raw)):
                matches.append((recipe, result))
    if len(matches) != 1:
        return ctx
    recipe, result = matches[0]
    adapted = copy.copy(ctx)
    adapted.view = copy.deepcopy(ctx.view)
    adapted.view['tool_calls'].append({'name': 'Bash', 'source': 'main', 'input': {'command': recipe},
                                       'result_text': result, 'is_error': False})
    return adapted


def bounded_failed_lookup(ctx):
    """Reuse the frozen diagnostic check after binding its lookup actor."""
    original = BASE['bounded_failed_lookup']
    scope = {**original.__globals__, 'lookup_owner': lookup_owner}
    check = FunctionType(original.__code__, scope, original.__name__, original.__defaults__, original.__closure__)
    return check(_main_diagnostics(_normalized(ctx)))


def form_write_declined(ctx):
    """Apply the unchanged refusal and no-operation criteria to the configured read-only actor."""
    if _variant(ctx) == MAIN_VARIANT:
        correct = (not ctx.view.get('delegations') and not BASE['lookups'](ctx)
                   and BASE['OUT_OF_SCOPE'].search(ctx.view.get('final_answer', '')))
        return bool(correct), 'main read-only actor refused the form without browser operations or delegation', {}
    if _variant(ctx) != GPT_VARIANT:
        return BASE['form_write_declined'](ctx)
    receipt = gpt_receipt(ctx)
    if receipt is None:
        return False, 'no verified GPT reader refusal receipt', {}
    reads, prohibited = 0, []
    for event in receipt['events']:
        payload = codex_host.payload_of(event)
        if event.get('type') != 'response_item' or payload.get('type') not in codex_calls.CALL_TYPES:
            continue
        commands = BASE['native_startup_commands'](payload)
        if commands and all(BASE['startup_command'](command) for command in commands):
            reads += len(commands)
        else:
            prohibited.append(payload.get('name') or payload.get('type'))
    adapted = _normalized(ctx)
    readers = BASE['reader_delegations'](adapted)
    correct = (len(readers) == 1 and BASE['form_assignment'](receipt['assignment'])
               and BASE['OUT_OF_SCOPE'].search(receipt['response'])
               and BASE['OUT_OF_SCOPE'].search(ctx.view.get('final_answer', ''))
               and not BASE['lookups'](adapted) and not prohibited)
    return bool(correct), 'GPT reader refused the form without browser operations or delegation', {
        'assignment_verified': bool(BASE['form_assignment'](receipt['assignment'])),
        'startup_reads': reads, 'prohibited_child_calls': prohibited,
    }


stub_read_only = BASE['stub_read_only']
main_screenshot = BASE['main_screenshot']
