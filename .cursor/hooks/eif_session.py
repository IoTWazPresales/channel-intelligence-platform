"""Session-local failure truth and closure; never a grant to execute.

Every guard denial, permanent or transient, is pre-execution: the action never
ran, so it creates no debt. A Windows PowerShell 5 parser rejection is also
pre-execution. Only an executed mutating failure becomes UNRESOLVED: a Shell
command that ran and failed (exit code != 0, timeout or interrupt after start),
or a failed Write/Delete. It is retired by the exact action succeeding, by a
later stop of a process this session started, or by the operator
`--acknowledge` command. Nothing here fabricates success. A read-only command
that exits non-zero is not debt. Historical (v1)
denial queues in `retry` are quarantined on the session's next hook and audited
(reviews.jsonl); they are never re-admitted and never treated as success.

Execution evidence. Cursor callbacks are trusted by event and failure_type
(`permission_denied` is a denial). The Claude Code adapter states
`eif_execution_evidence` on every failure callback; only `executed` (the error
text shows the action ran or was dispatched, see
eif_claude_adapter.failure_evidence) can create debt. `none` (no error text,
input validation, a denial, a protocol error before dispatch) and `untracked`
never do.

MCP. A failed MCP call that may mutate (the guard's mcp_failure_may_mutate:
anything not proven read-only by its tool name) becomes UNRESOLVED like a Shell
failure: an error/timeout callback, or an after-hook whose result reports
isError/error. Neither host reports whether a failed or timed-out MCP call
changed the server, so a dispatched mutation (for example a partially applied
migration) is presumed possibly applied; denials, pre-dispatch protocol errors
and read-only tools are never debt. A name is read-only only when every token
is in an explicit read-only vocabulary. Any unknown verb or token is a
mutation (`search_rollback`, `find_and_restart`, `get_and_invoke`). Names such
as `get_settings` and `list_assets` stay read-only. A write word (`replace`,
`edit`, `update`, `delete`, `create`, `set`, `put`, `patch`, `move`, `rename`,
and similar) is a mutation even when the name starts with `search` or `find`.
It clears on the exact call succeeding or through the external operator resolver
after reviewing the external system.
"""
import getpass
import hashlib
import json
import math
import os
from pathlib import Path
import re
import shlex
import signal
import subprocess
import sys
import tempfile
import time
import uuid

import eif_state
from eif_state import atomic_json, contained, file_lock, remaining_timeout

LEDGER = ('.eif/program/PROGRAM.yaml', '.eif/program/PROGRAM_LOG.ndjson')
# The generated programme view. The CLI rewrites it with the ledger, so a
# ledger commit carries it; it is never hand-edited.
LEDGER_VIEW = '.eif/PROGRAM.md'
LEDGER_STAGE = LEDGER + (LEDGER_VIEW,)
# Read-only listing of this project's unresolved failures. Allowed while the
# closure gate holds (like the verifier): it changes nothing.
REPORT_COMMAND = (r'\s*(?:python(?:3)?|py)(?:\.exe)?\s+-B\s+(?:\.[/\\])?\.cursor[/\\]hooks[/\\]eif_guard\.py\s+'
                  r'--report(?:\s+[0-9a-f]{64})?\s*')
# The one closure verifier, bare. PowerShell/cmd spellings of the same file and
# interpreter (backslashes, `.\`, python.exe, the py launcher) name the same
# action; denying them looped agents on "Remote closure proof pending".
VERIFY_COMMAND = (r'\s*(?:python(?:3)?|py)(?:\.exe)?\s+-B\s+(?:\.[/\\])?\.cursor[/\\]hooks[/\\]eif_guard\.py\s+'
                  r'--verify-closure\s+[0-9a-f]{64}\s+[0-9a-f]{32}\s*')
# Closure-gate recovery: commit/push/inspect the programme ledger and run the
# programme CLI while SESSION_COMMIT/PUSH/CLOSURE_REQUIRED holds. Workflow
# exception only; every normal shell/policy check (remote push grant,
# control-plane and destructive-path protection) still runs afterwards. No
# chaining, redirection, substitution or expansion characters.
RECOVERY_UNSAFE = re.compile(r'[;&|<>`$\r\n]')
RECOVERY_COMMAND = re.compile(
    r'\s*(?:git\s+(?:status|diff|log|show|rev-parse|branch|add|commit|push)(?:\s+[^\r\n]*)?'
    r'|python(?:3)?\s+(?:-B\s+)?\.eif/runtime/programme/program\.py\s+[^\r\n]+)\s*')
# Permanent refusals: only a policy or runtime change could change the outcome,
# so repeating the identical action is futile. Every deny code the guard can
# emit is classified in tools/test_retry_admission.py (PERMANENT must equal this
# set; RETRYABLE must equal TRANSIENT_DENIAL_CODES); a new code in neither fails
# that test. v2: no denial class creates debt (record_block always returns
# False). The class labels the denial in the operator log (`denial_class`) and
# in the quarantine record of legacy v1 queue entries.
NON_RETRYABLE_CODES = frozenset('''
FOREIGN_PATH FOREIGN_READ OUT_OF_OBSERVATION_SCOPE OUT_OF_CHANGE_SCOPE
CONTROL_PLANE_PROTECTED PROTECTED_PATH PROTECTED_DATABASE_WRITE
PROTECTED_DATABASE_FLAG PROTECTED_BRANCH PROGRAMME_PATH_PROTECTED
PROGRAMME_GIT_WORKTREE PROGRAMME_GIT_STAGE SENSITIVE_READ SENSITIVE_TOOL_READ
SECRET_IN_READ SECRET_PREWRITE TOOL_UNSUPPORTED TASK_NOT_OWNED NO_PROGRESS
MCP_DENY MCP_NOT_GRANTED MCP_OUTPUT_PATH BROWSER_OBSERVE_ONLY BROWSER_UNSAFE
ACTION_INFRASTRUCTURE ACTION_IDENTITY_MUTATION ACTION_FORCE_VCS ACTION_REMOTE_PUSH
ACTION_DESTRUCTIVE_DATA ACTION_DEPENDENCY ACTION_NETWORK NETWORK_DESTINATION
ACTION_ARTIFACT_WRITE ACTION_WRITE ACTION_DELETE SHELL_DENY
MCP_DESTRUCTIVE BROWSER_PUBLIC_MUTATE POST_EDIT_SECRET
PROTECTED_DATABASE_WRITE DESTRUCTIVE_LINKED_TREE SECRET_STAGE PROTECTED_BRANCH_PUSH SHIM_TOOL_UNMAPPED
POLICY_INTEGRITY SHELL_POLICY_REQUIRED MCP_POLICY_REQUIRED BOOTSTRAP BOOTSTRAP_MCP
IDENTITY_READ IDENTITY_SHELL IDENTITY_MCP IDENTITY_TOOL IDENTITY_MISMATCH IDENTITY_UNVERIFIED
HOOK_INPUT_INVALID UNKNOWN_REASON_CODE RUNTIME_INTEGRITY
'''.split())
# Transient refusals: the identical request can be admitted later under the same
# policy (fault cleared, budget renewed, origin observed). Still pre-execution,
# so still no debt; the agent may simply repeat the action later.
TRANSIENT_DENIAL_CODES = frozenset('''
HOOK_INTERNAL_ERROR HOOK_EMIT_FAILURE HOOK_LOG_FAILURE BUDGET_STATE_FAILURE
IDENTITY_GIT_FAILURE RUNTIME_LOCK_FAILURE BUDGET_EXHAUSTED BROWSER_INTERACT_ORIGIN
'''.split())
# Tools whose executed failure can leave a partial mutation. MCP tools are
# tracked by prefix (MCP:<tool>), gated by eif_executed_mutation like Shell.
FAILURE_TRACKED_TOOLS = frozenset({'Write', 'Delete', 'Shell'})
MCP_EVENTS = frozenset({'beforeMCPExecution', 'afterMCPExecution'})


# Operator session grants (tools/session_grant.py). A grant is an audited,
# time-limited admission for ONE session of one lean BLOCK class; it is written
# only by an operator command (guard --grant or tools/session_grant.py), never by a hook.
GRANT_CLASSES = frozenset({'db_write'})
GRANT_MAX_SEC = 24 * 3600
GRANT_MAX_MINUTES = 240


def _grant_target(root, session_key, reason):
    if not isinstance(session_key, str) or not re.fullmatch('[0-9a-f]{64}', session_key):
        raise ValueError('Session key must be 64 lowercase hex characters (from the denial message)')
    if not isinstance(reason, str) or not reason.strip() or len(reason) > 2000:
        raise ValueError('A nonempty reason of at most 2000 characters is required')
    path = contained(root, f'.eif/runtime-session/{session_key}.json')
    if not path.is_file():
        raise ValueError('No session state for that key; the session must have made at least one hook call')
    return path, reason.strip()


def issue_grant(root, session_key, grant_class, minutes, reason):
    """Write one audited, time-limited grant. Callers verify the runtime first."""
    if grant_class not in GRANT_CLASSES:
        raise ValueError('Only the db_write class can be granted')
    if not isinstance(minutes, int) or not 1 <= minutes <= GRANT_MAX_MINUTES:
        raise ValueError(f'--minutes must be between 1 and {GRANT_MAX_MINUTES}')
    path, reason = _grant_target(root, session_key, reason)
    with file_lock(path.with_suffix('.lock')):
        saved = read_state(path)
        if saved.get('identity_source') in NO_GRANT_SOURCES:
            raise ValueError(f'That session is identified by {saved["identity_source"]} (BACKLOG-232 lean '
                             'fallback); it can never hold a grant')
        grants = saved.setdefault('grants', [])
        if not isinstance(grants, list):
            raise ValueError('Invalid grant history; preserve and diagnose it')
        now = time.time()
        record = {'class': grant_class, 'session_key': path.stem, 'issued_at': now,
                  'expires_at': now + minutes * 60, 'reason': reason, 'actor': getpass.getuser(),
                  'actor_evidence': 'caller environment; not authenticated approval', 'project': str(root)}
        grants.append(record)
        log_resolution(root, path, {'fingerprint': None}, 'SESSION_GRANT',
                       f'{grant_class} until {record["expires_at"]:.0f} by {record["actor"]}: {reason}')
        atomic_json(path, saved)
    if valid_grant(read_state(path), grant_class, path.stem, time.time()) is None:
        raise ValueError('Grant was written but does not validate; inspect the session state')
    return {'session_key': path.stem, 'grant': record}


def revoke_grants(root, session_key, reason):
    path, reason = _grant_target(root, session_key, reason)
    with file_lock(path.with_suffix('.lock')):
        saved = read_state(path)
        now, revoked = time.time(), 0
        for record in saved.get('grants') or []:
            if isinstance(record, dict) and not record.get('revoked_at') and record.get('expires_at', 0) > now:
                record.update(revoked_at=now, revoke_reason=reason, revoked_by=getpass.getuser())
                revoked += 1
        if revoked:
            log_resolution(root, path, {'fingerprint': None}, 'SESSION_GRANT_REVOKED',
                           f'{revoked} grant(s) revoked: {reason}')
            atomic_json(path, saved)
    return {'session_key': path.stem, 'revoked': revoked}


def valid_grant(state, grant_class, session_key, now):
    """Newest unrevoked, unexpired grant of grant_class bound to session_key, else None."""
    grants = state.get('grants') if isinstance(state, dict) else None
    if not isinstance(grants, list) or grant_class not in GRANT_CLASSES:
        return None
    best = None
    for grant in grants:
        if not isinstance(grant, dict) or grant.get('class') != grant_class or grant.get('revoked_at'):
            continue
        if grant.get('session_key') != session_key:
            continue
        issued, expires = grant.get('issued_at'), grant.get('expires_at')
        if (not isinstance(issued, (int, float)) or not isinstance(expires, (int, float))
                or isinstance(issued, bool) or isinstance(expires, bool)
                or not math.isfinite(issued) or not math.isfinite(expires)):
            continue
        if issued > now + 60 or now >= expires or expires - issued > GRANT_MAX_SEC:
            continue
        if not isinstance(grant.get('reason'), str) or not grant['reason'].strip() or not grant.get('actor'):
            continue
        if best is None or issued > best['issued_at']:
            best = grant
    return best


def failure_tracked(tool):
    return tool in FAILURE_TRACKED_TOOLS or (isinstance(tool, str) and tool.startswith('MCP:'))


def denial_class(code):
    """permanent | transient | unclassified. Labels only; never admits debt."""
    if code in NON_RETRYABLE_CODES:
        return 'permanent'
    if code in TRANSIENT_DENIAL_CODES:
        return 'transient'
    return 'unclassified'


def verifier_command(command):
    return isinstance(command, str) and re.fullmatch(VERIFY_COMMAND, command) is not None


# BACKLOG-232. Cursor Project helpers on Windows send empty conversation_id and
# session_id but a transcript_path (IDENTITY_TOOL denial, ts 1794688772). When
# both ids are empty, a non-empty ABSOLUTE transcript_path identifies the
# session: 'tp-' + sha256(normalised path)[:32]. The raw path (it contains the
# user's profile directory) is never a key, a log value or a message.
# tool_use_id, model, cwd, workspace_roots and user_email are never identity;
# generation_id only through the lean fallback below. Anything else keeps
# 'unknown' (IDENTITY_TOOL for mutations).
_WINDOWS_ABSOLUTE = re.compile(r'^(?:[A-Za-z]:[\\/]|[\\/]{2}[^\\/]+[\\/][^\\/]+)')


def transcript_session_key(data):
    """'tp-<32 hex>' from an absolute transcript_path, else None. Host independent:
    a Windows path is normalised the Windows way (case and separators folded)."""
    raw = data.get('transcript_path') if isinstance(data, dict) else None
    if not isinstance(raw, str):
        return None
    text = raw.strip()
    if not text or '\x00' in text:
        return None
    if _WINDOWS_ABSOLUTE.match(text):
        import ntpath
        norm = ntpath.normcase(ntpath.normpath(text))
    elif text.startswith('/'):
        import posixpath
        norm = posixpath.normpath(text)
    else:
        return None
    return 'tp-' + hashlib.sha256(norm.encode('utf-8')).hexdigest()[:32]


# BACKLOG-232 decision (Warren, 2026-11-15): Cursor Project helpers on this PC
# send conversation_id "", empty session_id and transcript_path null on tool
# hooks (ts 1794735005). Under the LEAN profile ONLY, when both ids are empty
# and transcript_path is missing, empty or null, a non-empty generation_id
# identifies the session: 'gen-' + sha256(generation_id)[:32]. The guard sets
# LEAN_IDENTITY_FALLBACK per hook from the loaded, valid policy; it is False by
# default, so strict and any unloaded policy keep IDENTITY_TOOL. A
# generation_id session never holds an operator grant (see lean_db_grant and
# tools/session_grant.py). The raw generation_id is never a log value.
#
# Second decision (Warren, 2026-11-15): the probe showed generation_id empty
# too (Cursor bug: tool-execution hooks can arrive with every id blank). Under
# the LEAN profile ONLY, when conversation_id, session_id, transcript_path and
# generation_id are all empty, null or non-string, the call joins one shared
# session ANON_POOL_KEY (identity_source anonymous_pool). Every hard block
# still applies; the guard makes closure and retry debt advisory for the pool
# and the pool never holds an operator grant. A real id always wins.
LEAN_IDENTITY_FALLBACK = False
ANON_POOL_KEY = 'anon-lean'
NO_GRANT_SOURCES = frozenset({'generation_id', 'anonymous_pool'})
POOL_ID_FIELDS = ('conversation_id', 'session_id', 'transcript_path', 'generation_id')


def _blank(value):
    return value is None or (isinstance(value, str) and not value.strip())


def generation_session_key(data):
    """'gen-<32 hex>' under the lean fallback, else None."""
    if not LEAN_IDENTITY_FALLBACK or not isinstance(data, dict):
        return None
    if not _blank(data.get('transcript_path')):
        return None
    raw = data.get('generation_id')
    if not isinstance(raw, str):
        return None
    text = raw.strip()
    if not text or '\x00' in text:
        return None
    return 'gen-' + hashlib.sha256(text.encode('utf-8')).hexdigest()[:32]


def anonymous_pool_session(data):
    """True under the lean fallback when every id field is empty, null or non-string."""
    if not LEAN_IDENTITY_FALLBACK or not isinstance(data, dict):
        return False
    if _named_id(data, 'conversation_id') or _named_id(data, 'session_id'):
        return False
    return all(not isinstance(data.get(name), str) or not data.get(name).strip() for name in POOL_ID_FIELDS)


def identity_source(data):
    """Which payload field names the session: conversation_id, session_id,
    transcript_path, generation_id, anonymous_pool, or None ('unknown')."""
    if not isinstance(data, dict):
        return None
    if _named_id(data, 'conversation_id'):
        return 'conversation_id'
    if _named_id(data, 'session_id'):
        return 'session_id'
    if transcript_session_key(data):
        return 'transcript_path'
    if generation_session_key(data):
        return 'generation_id'
    if anonymous_pool_session(data):
        return 'anonymous_pool'
    return None


def no_grant_session(data):
    """A generation_id or anonymous-pool session never holds an operator grant."""
    return identity_source(data) in NO_GRANT_SOURCES


def pool_session(data):
    return identity_source(data) == 'anonymous_pool'


POOL_STATE_KEY = hashlib.sha256(ANON_POOL_KEY.encode('utf-8')).hexdigest()


def pool_state(key, state):
    """The verifier's view of the anonymous lean pool: its state file, under a
    valid lean policy, recorded by a pool boundary. Its retry debt is advisory
    (BACKLOG-232); every other session keeps the strict check."""
    return (LEAN_IDENTITY_FALLBACK and key == POOL_STATE_KEY
            and state.get('identity_source') == 'anonymous_pool')


def report_command(command):
    """The bare read-only `--report [<session-key>]` listing; nothing else."""
    return isinstance(command, str) and re.fullmatch(REPORT_COMMAND, command) is not None


_LEDGER_ADD_FLAGS = frozenset({'-v', '--verbose'})
_LEDGER_COMMIT_FLAGS = frozenset({'-q', '--quiet', '-s', '--signoff'})
_LEDGER_UNQUOTED_UNSAFE = frozenset(';&|<>()[]{}$`@%^!*?#~\r\n')


def _ledger_words(command):
    """Words of one simple command, or None when anything could chain, redirect,
    substitute, expand or glob. Inside single quotes all is literal; inside
    double quotes `$` and backtick expand (bash and PowerShell), so refuse them.
    A backslash before a quote is read differently by the shells: refuse it."""
    if not isinstance(command, str) or re.search(r'\\[\'"]', command):
        return None
    quote = None
    for ch in command:
        if quote:
            if ch == quote:
                quote = None
            elif ch in '\r\n' or (quote == '"' and ch in '$`'):
                return None
        elif ch in '\'"':
            quote = ch
        elif ch in _LEDGER_UNQUOTED_UNSAFE:
            return None
    if quote:
        return None
    import shlex
    lexer = shlex.shlex(command, posix=True)
    lexer.whitespace_split = True
    lexer.commenters = ''
    lexer.escape = ''
    try:
        return list(lexer)
    except ValueError:
        return None


def ledger_git_command(command, rels=None):
    """('add'|'commit', paths) for the one sanctioned agent form, else None.

    One plain `git add|stage <paths>` or `git commit -m <message> [--] <paths>`
    whose every path is a programme ledger file (PROGRAM.yaml,
    PROGRAM_LOG.ndjson) or the generated view (PROGRAM.md): the bare program
    `git` first (no -C, -c or --git-dir), no chaining, redirect, substitution
    or glob, and only quiet/verbose/signoff flags. A commit must name its
    paths, so it commits exactly those files whatever else is staged; never
    -a, --amend, -F or a pathspec file. The caller still runs the ledger
    integrity check and every other shell rule.
    """
    words = _ledger_words(command)
    if not words or len(words) < 3 or words[0].casefold() not in {'git', 'git.exe'}:
        return None
    sub, args = words[1], words[2:]
    if sub not in {'add', 'stage', 'commit'}:
        return None
    allowed = _LEDGER_ADD_FLAGS if sub in {'add', 'stage'} else _LEDGER_COMMIT_FLAGS
    paths, message, after_dashes, index = [], None, False, 0
    while index < len(args):
        word = args[index]
        if after_dashes or not word.startswith('-'):
            paths.append(word)
        elif word == '--':
            after_dashes = True
        elif sub == 'commit' and word in {'-m', '--message'}:
            if index + 1 >= len(args):
                return None
            message = args[index + 1]
            index += 1
        elif sub == 'commit' and word.startswith('--message='):
            message = word.split('=', 1)[1]
        elif word not in allowed:
            return None
        index += 1
    if sub == 'commit' and not (message or '').strip():
        return None
    stage = {str(rel).replace('\\', '/') for rel in (rels or LEDGER_STAGE)}
    normalized = []
    for path in paths:
        rel = path.replace('\\', '/')
        while rel.startswith('./'):
            rel = rel[2:]
        normalized.append(rel)
    if not normalized or any(rel not in stage for rel in normalized):
        return None
    return ('add' if sub == 'stage' else sub), normalized


def _named_id(data, field):
    """An id that names one session: text that is not blank, or a number. `true` or
    a blank string would give every such session the same record and grant."""
    value = data.get(field)
    if isinstance(value, str):
        return value if value.strip() else None
    return str(value) if type(value) is int and value else None


def conversation(data):
    explicit = _named_id(data, 'conversation_id') or _named_id(data, 'session_id')
    if explicit:
        return explicit
    return (transcript_session_key(data) or generation_session_key(data)
            or (ANON_POOL_KEY if anonymous_pool_session(data) else 'unknown'))


def identity_log_fields(data):
    """Log fields for a session identified by transcript_path or generation_id,
    else {}. The key prefix (12 hex) lets the operator read per-helper stability."""
    source = identity_source(data)
    if source == 'transcript_path':
        return {'identity_source': source, 'identity_key_prefix': transcript_session_key(data)[3:15]}
    if source == 'generation_id':
        return {'identity_source': source, 'identity_key_prefix': generation_session_key(data)[4:16]}
    if source == 'anonymous_pool':
        return {'identity_source': source}
    return {}


def state_path(root, data):
    key = hashlib.sha256(conversation(data).encode('utf-8')).hexdigest()
    return contained(root, f'.eif/runtime-session/{key}.json')


def read_state(path):
    # Keep schema v1 so a release rollback can still read every migrated file.
    if not path.exists():
        return {'version': 1, 'retry': [], 'unresolved': [], 'closure_required': False, 'started': False}
    state = json.loads(path.read_text(encoding='utf-8'))
    if (not isinstance(state, dict) or state.get('version') != 1
            or not isinstance(state.get('retry'), list)
            or not isinstance(state.get('closure_required'), bool)
            or not isinstance(state.get('unresolved', []), list)
            or not all(isinstance(item, dict) for item in state['retry'])
            or not all(isinstance(item, dict) for item in state.get('unresolved', []))):
        raise ValueError('invalid session state; preserve and repair it')
    for item in state['retry'] + state.get('unresolved', []):
        if not re.fullmatch('[0-9a-f]{64}', item.get('fingerprint', '')):
            raise ValueError('invalid session retry cursor')
    state.setdefault('unresolved', [])
    return state


def action(data):
    event = data.get('hook_event_name')
    tool = {'Bash':'Shell','PowerShell':'Shell','Edit':'Write','MultiEdit':'Write','NotebookEdit':'Write'}.get(data.get('tool_name'), data.get('tool_name')) or ''
    inp = data.get('tool_input')
    if isinstance(inp, str):
        try:
            inp = json.loads(inp)
        except ValueError:
            pass
    if event in {'beforeShellExecution','BeforeShellExecution'}:
        tool, inp = 'Shell', {'command': data.get('command', '')}
    elif event == 'BeforeReadFile' or event == 'beforeReadFile':
        tool, inp = 'Read', {'file_path': data.get('file_path', '')}
    elif event in MCP_EVENTS and isinstance(tool, str) and tool and not tool.startswith('MCP:'):
        # Cursor names the tool bare on MCP events and MCP:<tool> on
        # preToolUse/postToolUse*; one call must have one identity.
        tool = 'MCP:' + tool
    if tool == 'Shell' and isinstance(inp, dict):
        roots = data.get('workspace_roots') or []
        cwd = inp.get('cwd') or data.get('cwd') or (roots[0] if roots else '')
        inp = {'command': inp.get('command', '')}
        if cwd:
            base = Path(data.get('cwd') or (roots[0] if roots else '.'))
            inp['cwd'] = str((base / cwd).resolve())
    return tool, inp


def fingerprint(data):
    tool, inp = action(data)
    server = data.get('command')
    if str(tool).startswith('MCP:') and isinstance(server, str) and server.startswith('mcp__'):
        tool = f'{tool}@{server}'       # two servers can have a tool of one name
    raw = json.dumps([tool, inp], sort_keys=True, ensure_ascii=True, separators=(',', ':'))
    return hashlib.sha256(raw.encode('ascii')).hexdigest()


def output(data):
    # Cursor Shell has delivered tool_response; other adapters use tool_output.
    value = data.get('tool_output', data.get('tool_response'))
    if isinstance(value, str):
        try:
            value = json.loads(value)
        except ValueError:
            return None
    return value if isinstance(value, dict) else None


def successful_output(tool, data):
    result = output(data)
    if tool == 'Shell':
        # A background spawn is neither success nor an actual failure.
        return bool(result and type(result.get('exitCode')) is int
                    and result['exitCode'] == 0)
    return result is not None and not result.get('error')


def reported_error(data):
    """True when an after-hook result itself reports failure.

    Covers tool_output/tool_response and Cursor afterMCPExecution result_json:
    an MCP CallToolResult with isError, or a non-empty `error`. A Shell exit
    code is judged separately; unparseable text is not evidence either way.
    """
    values = [output(data)]
    raw = data.get('result_json')
    if isinstance(raw, str):
        try:
            raw = json.loads(raw)
        except ValueError:
            raw = None
    values.append(raw if isinstance(raw, dict) else None)
    return any(value is not None and (value.get('isError') is True or bool(value.get('error')))
               for value in values)


def static_powershell_syntax_failure(data):
    """Exempt only a complete, unexecuted Windows PowerShell 5 parser block."""
    tool, inp = action(data)
    result = output(data)
    if tool != 'Shell' or not isinstance(inp, dict) or result is None:
        return False
    if result.get('exitCode') not in {1, -1} or str(result.get('stdout') or ''):
        return False
    stderr = str(result.get('stderr') or '')
    parser = re.compile(r'^(?:[^\r\n]*:\s*)?At line:\d+ char:\d+\r?\n.*\r?\n(?:\s*\+\s*[^\r\n]*)+$', re.S)
    if not ((re.search(r"The token '&&' is not a valid statement separator in this version", stderr)
             or re.search(r"The string is missing the terminator|InvalidEndOfLine", stderr))
            and re.search(r'ParserError', stderr) and parser.fullmatch(stderr.strip())):
        return False
    command = inp.get('command', '') or data.get('command', '')
    if not isinstance(command, str) or re.search(chr(60)+chr(35)+"|@["+chr(39)+chr(34)+"]", command):
        return False
    # Existing conservative token scanner: no general ParserError exemption.
    clean=[]; quote=None; i=0
    while i < len(command):
        c=command[i]
        if quote:
            if c == quote:
                if i and command[i-1] in {'\\','`'}: return False
                quote=None
            i+=1; continue
        if c in chr(39)+chr(34): quote=c; i+=1; continue
        if c == '#':
            e=command.find('\n',i); i=len(command) if e<0 else e; continue
        clean.append(c); i+=1
    return quote is None and bool(re.search(r'(?<![&|])(?:&&|\|\|)(?![&|])', ''.join(clean)))


def verifier_action(data):
    tool, inp = action(data)
    return tool == 'Shell' and isinstance(inp, dict) and verifier_command(inp.get('command', ''))


def recovery_action(data):
    """Closure-gate workflow exception; never a policy grant (see RECOVERY_COMMAND)."""
    tool, inp = action(data)
    if tool in {'Read', 'ReadLints', 'Grep', 'Glob', 'List'}:
        return True
    if tool != 'Shell' or not isinstance(inp, dict):
        return False
    command = inp.get('command', '')
    if verifier_command(command) or report_command(command) or ledger_git_command(command):
        return True
    if not isinstance(command, str):
        return False
    if read_only_shell(command):
        return True
    if RECOVERY_UNSAFE.search(command):
        return False
    return RECOVERY_COMMAND.fullmatch(command) is not None


# Read-only shell passes the closure gate the same way the Read tool does
# ("reads remain available"). Workflow exception only: the guard's shell policy
# (identity, control plane, scopes, the six lean blocks) still decides afterwards.
# Deliberately narrow: only text that is provably plain words, on every shell.
# The command may use ASCII letters, digits, space, tab, quotes and
# _ . / \ : = + ~ * ? - plus the separators ; | && ||. Anything else is refused,
# quoted or not: redirection and process substitution (< >), every PowerShell or
# bash expression form (( ) { } [ ] @( $( $ , % ! ^ # and backticks: grouping,
# subexpressions, arrays, script blocks, ForEach-Object's `%`, history), a
# single & (call operator or background), newlines, and non-ASCII (PowerShell
# reads typographic dashes and quotes as operators). Every simple command must
# also be a listed program, so dot-sourcing (`. x.ps1`), Invoke-Expression/iex
# and ForEach-Object are refused, and so is a -ArgumentList style parameter.
READ_ONLY_SHELL_PLAIN = re.compile(r'''[A-Za-z0-9 \t_./\\:=+~*?'";|&-]*''')
READ_ONLY_SHELL_SPLIT = re.compile(r'&&|\|\||[;|]')
READ_ONLY_PROGRAMS = frozenset('''
pwd ls dir cat head tail wc grep egrep fgrep rg echo stat du df uname whoami id
basename dirname realpath readlink true which
get-location gl get-content gc get-childitem gci test-path resolve-path get-item gi select-string sls
'''.split())
READ_ONLY_RG_EXEC = frozenset({'--pre', '--hostname-bin'})
READ_ONLY_FIND_WRITERS = frozenset({'-delete', '-exec', '-execdir', '-ok', '-okdir',
                                    '-fprint', '-fprint0', '-fprintf', '-fls'})
READ_ONLY_GIT = frozenset('''status diff log show rev-parse ls-files ls-tree cat-file blame
show-ref for-each-ref describe shortlog grep'''.split())
# Options that write a file or run a program from an otherwise read-only git command.
READ_ONLY_GIT_WRITERS = ('--output', '-O', '--open-files-in-pager', '--ext-diff', '--exec')
READ_ONLY_GIT_BRANCH = frozenset({'-a', '-r', '-v', '-vv', '--all', '--remotes', '--verbose',
                                  '--list', '--show-current', '--no-color'})
READ_ONLY_GIT_CONFIG = frozenset({'--get', '--get-all', '--get-regexp', '--list', '-l'})


def read_only_git(words):
    i = 1
    while i < len(words) and words[i].startswith('-'):
        if words[i] == '-C' and i + 1 < len(words):
            i += 2
        elif words[i] == '--no-pager':
            i += 1
        else:
            return False  # -c/--git-dir/--exec-path and the like can run code.
    if i >= len(words):
        return False
    sub, args = words[i].casefold(), words[i + 1:]
    if sub in READ_ONLY_GIT:
        return not any(a.startswith(READ_ONLY_GIT_WRITERS) for a in args)
    if sub == 'remote':
        return (all(a in {'-v', '--verbose'} for a in args)
                or (bool(args) and args[0] == 'get-url' and len([a for a in args[1:] if not a.startswith('-')]) <= 1
                    and all(a in {'--push', '--all'} for a in args[1:] if a.startswith('-'))))
    if sub == 'branch':
        return all(a in READ_ONLY_GIT_BRANCH for a in args)
    if sub == 'config':
        return bool(args) and args[0] in READ_ONLY_GIT_CONFIG and len(args) <= 2
    return False


def _script_parameter(word):
    """-ArgumentList (any unambiguous prefix, as PowerShell accepts) or -Args."""
    name = word.casefold()
    return name == '-args' or (len(name) >= 4 and name.startswith('-') and 'argumentlist'.startswith(name[1:]))


def read_only_shell(command):
    """True only for shell text made of listed read-only simple commands."""
    if not isinstance(command, str) or not command.strip() or not READ_ONLY_SHELL_PLAIN.fullmatch(command):
        return False
    for segment in READ_ONLY_SHELL_SPLIT.split(command):
        if '&' in segment:
            return False  # A single &: PowerShell's call operator, or background.
        try:
            words = shlex.split(segment, posix=True)
        except ValueError:
            return False
        if not words or words[0] in {'.', 'source'}:
            return False
        if any(_script_parameter(w) for w in words[1:]):
            return False
        # A path-qualified program (./scripts/ls, .\scripts\cat.ps1, /usr/bin/ls)
        # runs whatever is at that path, not the listed command. Read the raw
        # token: POSIX shlex drops backslashes.
        if re.search(r'[\\/]', segment.split(None, 1)[0]):
            return False
        program = words[0].casefold().removesuffix('.exe')
        if program == 'git':
            if not read_only_git(words):
                return False
        elif program == 'find':
            if any(w.casefold() in READ_ONLY_FIND_WRITERS for w in words[1:]):
                return False
        elif program == 'rg':
            # --pre runs a program on every file; --hostname-bin runs one to
            # get the hostname for hyperlinks.
            if any(w.split('=', 1)[0] in READ_ONLY_RG_EXEC for w in words[1:]):
                return False
        elif program not in READ_ONLY_PROGRAMS:
            return False
    return True


def record_block(root, data, code, outside_boundary=False):
    """A guard denial is pre-execution by construction, so it never creates debt.

    Returns False (no obligation admitted) for every code, permanent or
    transient, and never touches session state; denial_class() labels the code.
    """
    return False


def log_resolution(root, path, item, kind, detail):
    record = {'ts': int(time.time()), 'session_file': Path(path).name,
              'fingerprint': item.get('fingerprint'), 'kind': kind, 'detail': detail}
    contained(root, '.eif/runtime-session').mkdir(parents=True, exist_ok=True)
    review = contained(root, '.eif/runtime-session/reviews.jsonl')
    with file_lock(review.with_suffix('.lock')), review.open('a', encoding='utf-8') as f:
        f.write(json.dumps(record, separators=(',', ':')) + '\n')
        f.flush()


def executed_failure(root, data):
    """Record an executed mutating failure as UNRESOLVED; True when recorded.

    Never records a denial (failure_type permission_denied), an adapter
    callback without execution evidence, a PowerShell 5 parser rejection, or a
    read-only Shell command / MCP tool (eif_executed_mutation false).
    """
    event = str(data.get('hook_event_name') or '').casefold()
    if event not in {'posttooluse', 'posttoolusefailure', 'aftermcpexecution'}:
        return False
    tool = action(data)[0]
    if not failure_tracked(tool):
        return False
    if tool.startswith('MCP:'):
        return _mcp_failure(root, data, tool, event)
    failed_callback = event == 'posttoolusefailure'
    # The adapter states its evidence; anything but 'executed' is no debt.
    evidence = data.get('eif_execution_evidence')
    if failed_callback and (data.get('failure_type') == 'permission_denied'
                            or (evidence is not None and evidence != 'executed')):
        return False
    if static_powershell_syntax_failure(data):
        return False
    result = output(data)
    if tool == 'Shell':
        if not data.get('eif_executed_mutation'):
            return False
        # postToolUse only reports a failure through an integer nonzero exit.
        if not failed_callback and (result is None or type(result.get('exitCode')) is not int
                                    or result['exitCode'] == 0):
            return False
    elif not failed_callback:
        return False
    return _record_unresolved(root, data, tool)


def _mcp_failure(root, data, tool, event):
    """A dispatched MCP call that may mutate and did not report success."""
    if not data.get('eif_executed_mutation'):
        return False
    if event == 'posttoolusefailure':
        evidence = data.get('eif_execution_evidence')
        if data.get('failure_type') == 'permission_denied' or (evidence is not None and evidence != 'executed'):
            return False
    elif not reported_error(data):
        return False
    return _record_unresolved(root, data, tool)


# Same shapes the guard uses to refuse secret-like file content. Stored command
# text is redacted with these before it is truncated; the value never lands
# in the session file.
_RECORD_SECRET_PATTERNS = [
    re.compile(r'-----BEGIN (?:RSA |EC |OPENSSH |DSA )?PRIVATE KEY-----'),
    re.compile(r'\bAKIA[0-9A-Z]{16}\b'),
    re.compile(r'\b(?:sk|rk|pk)-(?:live|prod|test)?[-_A-Za-z0-9]{20,}\b', re.I),
    re.compile(r'(?im)^\s*(?:password|passwd|secret|api[_-]?key|access[_-]?token|refresh[_-]?token|private[_-]?key)\s*[:=]\s*["\']?([^\s"\']{8,})'),
    # The same names as a command writes them: an option, an assignment, a header, a URL.
    re.compile(r'(?i)(?<![A-Za-z0-9])-{1,2}(?:[a-z0-9]+[-_])*(?:password|passwd|pwd|secret|token|api[-_]?key|access[-_]?key|private[-_]?key)'
               r'(?:[ \t]*[=:][ \t]*|[ \t]+)(?:"(?!\$)[^"\n]+"|\'[^\'\n]+\'|(?![-$"\'\s])[^\s"\';|&]+)'),
    re.compile(r'(?i)\b[A-Z0-9_]*(?:PASSWORD|PASSWD|SECRET|TOKEN|API_?KEY|ACCESS_?KEY|PRIVATE_?KEY)[ \t]*=[ \t]*'
               r'(?:"(?!\$)[^"\n]{4,}"|\'[^\'\n]{4,}\'|(?![$"\'\s(])[^\s"\';|&()]{4,})'),
    re.compile(r'(?i)(?<=;)\s*(?:pwd|pass)\s*=\s*[^;\s"\']+'),        # a connection string
    re.compile(r'(?i)\b(?:authorization\s*:\s*)?(?:bearer|basic)\s+[A-Za-z0-9._~+/=-]{12,}'),
    re.compile(r'\b(?:gh[pousr]_[A-Za-z0-9]{20,}|github_pat_[A-Za-z0-9_]{20,}|xox[abprs]-[A-Za-z0-9-]{10,})'),
    # curl's own forms: -u name:value, and a header that names a key.
    re.compile(r'(?<!\S)(?:-u|--user|--proxy-user|-U)(?:[ \t]+|=)?(?:"[^"$\n:]+:[^"$\n]+"|\'[^\'\n:]+:[^\'\n]+\'|[^\s"\'$:/]+:[^\s"\'$/]+(?!\S))'),
    re.compile(r'(?i)\b(?:x-)?[a-z0-9-]*(?:api-?key|token|secret|password|auth|authorization|cookie)[ \t]*:[ \t]*(?![$\s"\'])[^"\'$\n]{6,}'),
    re.compile(r'(?<=://)[^\s/@:"\'$]{12,}(?=@)'),       # a token alone before the @
    re.compile(r'(?<=://)[^\s/@:"\']+:[^\s/@"\'$]+(?=@)'),
]
# Where a command can start: not inside the text another command prints.
AT_COMMAND = r'(?i)(?:^|[\n;&|({]|(?:^|\s)(?:-c|-Command|/c|sudo|then|do)\s+["\']?)\s*'
_STOP_PID_RES = (
    re.compile(AT_COMMAND + r'taskkill(?:\.exe)?\b(?:\s+/\w+)*\s+/PID\s+(\d+)\b'),
    re.compile(AT_COMMAND + r'Stop-Process\b[^;|\n]*?\s+-Id\s+(\d+)\b'),
    re.compile(AT_COMMAND + r'kill\s+(?:-\S+\s+)*(\d+)\b'),
)
COMMAND_TEXT_LIMIT = 500
# Exact replay text kept with an obligation (bytes of its JSON form). The
# fingerprint covers the whole action, so only the exact text can clear it.
REPLAY_LIMIT = 16 * 1024


def redact_command(text, limit=COMMAND_TEXT_LIMIT):
    """Secret-like substrings become [SECRET]; the result is at most `limit` characters."""
    text = str(text or '')
    for pattern in _RECORD_SECRET_PATTERNS:
        text = pattern.sub('[SECRET]', text)
    if limit is not None and len(text) > limit:
        text = text[:limit]
    return text


def replay_record(data, tool):
    """(replay, redacted, omitted) for an obligation record.

    replay is the exact Shell input ({command, cwd}) that clears the
    obligation when it succeeds again. It is kept only when redaction changes
    nothing and its JSON is at most REPLAY_LIMIT bytes; otherwise None, with
    `redacted` true when secret-like text was the reason. Other tools have no
    replayable text here (a Write body is not copied into session state).
    """
    _, inp = action(data)
    if tool != 'Shell' or not isinstance(inp, dict) or not isinstance(inp.get('command'), str):
        return None, False, 'not_shell'
    command = inp['command']
    if redact_command(command, limit=None) != command:
        return None, True, 'secret'
    replay = {'command': command}
    if inp.get('cwd'):
        replay['cwd'] = inp['cwd']
    if len(json.dumps(replay, ensure_ascii=True)) > REPLAY_LIMIT:
        return None, False, 'too_large'
    return replay, False, None


def command_label(data, tool):
    _, inp = action(data)
    if isinstance(inp, dict) and isinstance(inp.get('command'), str):
        return inp['command']
    if isinstance(inp, dict):
        target = inp.get('file_path') or inp.get('path') or inp.get('target_file') or ''
        return f'{tool} {target}'.strip()
    return str(tool or '')


def stop_pids(command):
    """Process ids a command explicitly stops. Other commands stop nothing."""
    if not isinstance(command, str) or not command.strip():
        return set()
    found = set()
    # Quoted text is printed or searched, unless a shell is told to run it.
    command = re.sub(r'''(?i)((?:-c|-Command|/c)\s+)?("(?:[^"`\\]|[`\\].)*"|'[^']*')''', lambda m: m.group(0) if m.group(1) else "''", command)
    command = re.sub(r'(?m)(?:^|(?<=[\s;]))#.*$', '', command)      # a comment runs nothing
    # -WhatIf only shows what that one command would stop.
    command = re.sub(r'[^;|\n{}&]+', lambda m: '' if re.search(r'(?i)\s-wh?(?:a(?:t(?:i(?:f)?)?)?)?(?=[\s)]|$)', m.group(0)) else m.group(0), command)
    for pattern in _STOP_PID_RES:
        for match in pattern.finditer(command):
            found.add(match.group(1))
    return found


def process_ids(data):
    """Ids a started shell or task reported, as (kind, text) pairs."""
    found = []
    result = output(data)
    if isinstance(result, dict):
        for key in ('pid', 'shell_id', 'task_id', 'agent_id'):
            value = result.get(key)
            if isinstance(value, bool) or value is None:
                continue
            text = str(value).strip()
            if key == 'pid':
                if text.isdigit() and int(text) > 0:
                    found.append(('pid', text))
            elif text:
                found.append((key, text))
    _, inp = action(data)
    if isinstance(inp, dict):
        for key in ('task_id', 'shell_id', 'agent_id', 'id'):
            value = inp.get(key)
            if isinstance(value, bool) or value is None:
                continue
            text = str(value).strip()
            if text:
                found.append((key if key != 'id' else 'task_id', text))
    return found


def task_stop_target(inp):
    if not isinstance(inp, dict):
        return None
    for key in ('task_id', 'shell_id', 'agent_id', 'id'):
        value = inp.get(key)
        if isinstance(value, bool) or value is None:
            continue
        text = str(value).strip()
        if text and not (key == 'id' and not text):
            return text
    return None


def _process_list(state):
    procs = state.get('processes')
    if not isinstance(procs, list):
        procs = []
        state['processes'] = procs
    return procs


def _suppress_stopped_failure(state, data):
    """A failure of a process this session already stopped is not new debt.

    A later run of the same command is recorded once that run has its own
    process id that is not stopped. A failure that names a stopped pid is
    the death of that process.
    """
    if str(action(data)[0]).startswith('MCP:') or action(data)[0] == 'Write':
        return False            # an `id` there is a record, not a process
    fp = fingerprint(data)
    ids = {ident for _, ident in process_ids(data)}
    procs = _process_list(state)
    if ids and any(p.get('stopped') and str(p.get('id')) in ids for p in procs if isinstance(p, dict)):
        return True
    same = [p for p in procs if isinstance(p, dict) and p.get('fingerprint') == fp]
    return bool(same) and all(p.get('stopped') for p in same) and not ids


def _retire_fingerprint(root, path, state, fp, resolution, detail):
    if not fp:
        return False
    changed = False
    for item in state.get('unresolved', []):
        if item.get('fingerprint') == fp and not item.get('retired'):
            item['retired'] = True
            item['resolution'] = resolution
            log_resolution(root, path, item, resolution, detail)
            changed = True
    return changed


def _record_unresolved(root, data, tool):
    path = state_path(root, data)
    with file_lock(path.with_suffix('.lock')):
        state = read_state(path)
        if _suppress_stopped_failure(state, data):
            return False
        replay, redacted, omitted = replay_record(data, tool)
        item = {'fingerprint': fingerprint(data), 'tool': tool,
                'reason_code': 'POST_TOOL_FAILURE', 'kind': 'EXECUTED_MUTATION_ATTEMPT',
                'command': redact_command(command_label(data, tool)),
                'replay': replay, 'redacted': redacted,
                'attempts': 1, 'at': int(time.time())}
        if omitted:
            item['replay_omitted'] = omitted
        state.setdefault('unresolved', [])
        # One live obligation per action; retired history stays as evidence.
        state['unresolved'] = [x for x in state['unresolved']
                               if x['fingerprint'] != item['fingerprint'] or x.get('retired')]
        state['unresolved'].append(item)
        log_resolution(root, path, item, 'EXECUTED_FAILURE', 'actual failure; no success claimed')
        atomic_json(path, state)
    return True


def pending(root, data):
    """Live legacy (v1) retry entries of THIS session only, oldest first.

    `data` is required: the v1 project-global scan is gone, and a call without
    a session would silently prove nothing. Entries are quarantined by
    legacy_denials() on the session's next hook, so a live entry here only
    exists between a v1 write and that hook. Executed failures are unresolved().
    """
    path = state_path(root, data)
    with file_lock(path.with_suffix('.lock')):
        state = read_state(path)
    return [(item.get('at', 0), str(path), item) for item in state.get('retry', [])
            if not item.get('retired')]


def legacy_denials(root, data):
    """Mark current session's known legacy pre-hook denies retired durably."""
    path = state_path(root, data)
    with file_lock(path.with_suffix('.lock')):
        state = read_state(path)
        count = 0
        for item in state.get('retry', []):
            if item.get('retired'):
                continue
            item['retired'] = True
            item['resolution'] = 'LEGACY_PREEXECUTION_DENIAL_NEVER_EXECUTED'
            item['denial_class'] = denial_class(item.get('reason_code'))
            log_resolution(root, path, item, 'LEGACY_DENIED_QUARANTINE',
                           f'{item.get("reason_code")} ({item["denial_class"]}); no execution/success claimed')
            count += 1
        if count:
            state['retry_history'] = state.get('retry_history', []) + state['retry']
            state['retry'] = []
            atomic_json(path, state)
    return count


def record_success(root, data):
    tool = action(data)[0]
    if data.get('hook_event_name','').casefold() not in {'posttooluse', 'aftermcpexecution'}:
        return
    # For Cursor Write/Delete/MCP after hooks with no output payload, the event
    # itself carries executed success evidence. Shell still requires exit 0, and
    # postToolUseFailure or background spawn is never a successful output.
    if tool == 'Shell' and not successful_output(tool, data):
        return
    if reported_error(data):
        return
    path = state_path(root, data)
    fp = fingerprint(data)
    with file_lock(path.with_suffix('.lock')):
        state = read_state(path)
        changed = False
        for kind in ('retry', 'unresolved'):
            for item in list(state.get(kind, [])):
                if item.get('retired'):
                    continue
                if item['fingerprint'] == fp:
                    item['retired'] = True
                    item['resolution'] = 'EXACT_SUCCESS'
                    log_resolution(root, path, item, 'MATCHING_SUCCESS', 'exact successful action')
                    changed = True
            if kind == 'retry':
                # Retired legacy entries leave the v1 queue (a rollback's
                # pending() reads only `retry`) and are kept as history.
                done = [x for x in state['retry'] if x.get('retired')]
                if done:
                    state['retry_history'] = state.get('retry_history', []) + done
                    state['retry'] = [x for x in state['retry'] if not x.get('retired')]
        if changed:
            atomic_json(path, state)


def unresolved(root, data):
    path = state_path(root, data)
    with file_lock(path.with_suffix('.lock')):
        state = read_state(path)
    return [item for item in state.get('unresolved', []) if not item.get('retired')]


def _session_selected(path, session_key):
    if session_key is None:
        return True
    key = str(session_key)
    stem = path.stem
    if stem == key or stem == hashlib.sha256(key.encode('utf-8')).hexdigest():
        return True
    return False


def unresolved_report(root, session_key=None):
    """Live unresolved entries, newest first.

    `session_key` is either the conversation id or the session file stem
    (sha256 of that id). Omit it to read every session. This is a report,
    never a gate.
    """
    rows = []
    directory = contained(root, '.eif/runtime-session')
    if not directory.is_dir():
        return rows
    for path in directory.glob('*.json'):
        if path.name.endswith('.lock'):
            continue
        if not _session_selected(path, session_key):
            continue
        with file_lock(path.with_suffix('.lock')):
            state = read_state(path)
        for item in state.get('unresolved', []):
            if not item.get('retired'):
                row = dict(session_file=path.name, session_key=path.stem, **item)
                # Records written before replay was kept have no exact text.
                row.setdefault('replay', None)
                row.setdefault('redacted', None)
                rows.append(row)
    rows.sort(key=lambda row: row.get('at') or 0, reverse=True)
    return rows


FOLLOWUP_COMMAND_DISPLAY = 160


def _followup_key(failed, code, message):
    if failed:
        return 'unresolved:' + ','.join(sorted(item['fingerprint'] for item in failed))
    # A fresh closure request id alone is not a new obligation: the next
    # denied call carries the current id.
    return 'closure:' + code + ':' + re.sub(r'\b[0-9a-f]{32,64}\b', '<id>', str(message))


def stop_followup(root, data, failed, closed, code, message):
    """The Stop follow-up for this obligation set, or None when already sent.

    A follow-up re-prompts the agent. Sent on every stop while the set was
    unchanged, it looped agents that cannot clear an item (only an exact
    replay or the operator can). The set last prompted is kept in the session
    file (`followup_prompted`; schema v1, absent in older files, which then
    prompt once). Closure stays refused regardless: this changes only
    whether the agent is prompted again.
    """
    if closed and not failed:
        return None
    path = state_path(root, data)
    key = _followup_key(failed, code, message)
    with file_lock(path.with_suffix('.lock')):
        state = read_state(path)
        prompted = state.get('followup_prompted')
        if isinstance(prompted, dict) and prompted.get('key') == key:
            return None
        state['followup_prompted'] = {
            'key': key, 'at': int(time.time()),
            'fingerprints': sorted(item['fingerprint'] for item in failed)}
        atomic_json(path, state)
    if not failed:
        return (f'EIF closure incomplete ({code}): {message} Do not claim closure. '
                'This follow-up is not repeated until the closure state changes.')
    lines = [f'EIF unresolved executed mutation failure: {len(failed)} action(s) in this session; '
             'closure is refused until each is cleared. Do not claim closure.']
    for item in failed:
        shown = str(item.get('command') or item.get('tool') or '').replace('\r', ' ').replace('\n', ' ')
        if len(shown) > FOLLOWUP_COMMAND_DISPLAY:
            shown = shown[:FOLLOWUP_COMMAND_DISPLAY] + '...'
        lines.append(f'- {item["fingerprint"]} {item.get("tool")}: {shown}')
    lines.append('An exact successful replay of the same action (same text, same working directory) clears it. '
                 f'`python -B .cursor/hooks/eif_guard.py --report {path.stem}` lists the exact replay text. '
                 'Otherwise report these fingerprints to the operator once and stop: the operator resolves them '
                 'with --acknowledge after checking what the action changed. '
                 'This follow-up is not repeated until the set changes.')
    return '\n'.join(lines)


def session_started(root, data, ident):
    """True when this session recorded `ident` as a process or task it started."""
    if not ident:
        return False
    path = state_path(root, data)
    if not path.exists():
        return False
    with file_lock(path.with_suffix('.lock')):
        state = read_state(path)
    return any(isinstance(item, dict) and str(item.get('id')) == str(ident)
               for item in state.get('processes') or [])


def note_processes(root, data):
    """Remember a shell/task this session started, and retire debt when it is stopped.

    A stop is a successful taskkill /PID, Stop-Process -Id, kill, or TaskStop
    of an id recorded for this session. The operator's --acknowledge path is
    separate and does not run here.
    """
    event = str(data.get('hook_event_name') or '').casefold()
    if event not in {'posttooluse', 'posttoolusefailure', 'aftermcpexecution'}:
        return
    tool = action(data)[0]
    path = state_path(root, data)
    with file_lock(path.with_suffix('.lock')):
        state = read_state(path)
        changed = False
        if tool in {'Shell', 'Task'}:
            procs = _process_list(state)
            fp = fingerprint(data)
            for kind, ident in process_ids(data):
                if any(isinstance(item, dict) and item.get('kind') == kind and item.get('id') == ident
                       for item in procs):
                    continue
                procs.append({'kind': kind, 'id': ident, 'fingerprint': fp, 'tool': tool,
                              'stopped': False, 'at': int(time.time())})
                changed = True
            if len(procs) > 200:
                del procs[:-200]
                changed = True
        if event == 'posttooluse' and tool == 'Shell' and successful_output(tool, data):
            _, inp = action(data)
            pids = stop_pids(inp.get('command') if isinstance(inp, dict) else '')
            for proc in _process_list(state):
                if not isinstance(proc, dict) or proc.get('stopped') or proc.get('kind') != 'pid':
                    continue
                if proc.get('id') in pids:
                    proc['stopped'] = True
                    _retire_fingerprint(root, path, state, proc.get('fingerprint'), 'STOPPED',
                                        f'process {proc.get("id")} stopped by this session')
                    changed = True
        if event == 'posttooluse' and tool == 'TaskStop' and not reported_error(data):
            ident = task_stop_target(action(data)[1])
            if ident:
                for proc in _process_list(state):
                    if isinstance(proc, dict) and not proc.get('stopped') and str(proc.get('id')) == ident:
                        proc['stopped'] = True
                        _retire_fingerprint(root, path, state, proc.get('fingerprint'), 'STOPPED',
                                            f'task {ident} stopped by this session')
                        changed = True
        if changed:
            atomic_json(path, state)


def acknowledge(root, fp, reason):
    """Retire one unresolved entry. Caller is the operator CLI, never the hook."""
    if not re.fullmatch(r'[0-9a-f]{64}', str(fp or '')):
        return 'INVALID_FINGERPRINT'
    reason = redact_command(reason)
    if not reason.strip():
        return 'REASON_REQUIRED'
    directory = contained(root, '.eif/runtime-session')
    if not directory.is_dir():
        return 'NO_MATCHING_OBLIGATION'
    matches = []
    for path in directory.glob('*.json'):
        if not path.is_file() or path.name.endswith('.lock'):
            continue
        state = read_state(path)
        live = [item for item in state.get('unresolved', [])
                if item.get('fingerprint') == fp and not item.get('retired')]
        if live:
            matches.append(path)
    if not matches:
        return 'NO_MATCHING_OBLIGATION'
    if len(matches) != 1:
        return 'NO_UNIQUE_MATCHING_OBLIGATION'
    path = matches[0]
    with file_lock(path.with_suffix('.lock')):
        state = read_state(path)
        live = [item for item in state.get('unresolved', [])
                if item.get('fingerprint') == fp and not item.get('retired')]
        if len(live) != 1:
            return 'NO_MATCHING_OBLIGATION'
        item = live[0]
        item['retired'] = True
        item['resolution'] = 'OPERATOR_ACKNOWLEDGED'
        item['acknowledge_reason'] = reason
        log_resolution(root, path, item, 'OPERATOR_ACKNOWLEDGED', reason)
        atomic_json(path, state)
    return 'ACKNOWLEDGED'


# Off the hook path (the explicit verifier) there is no invocation deadline.
# The 2 s hook budget was too tight there: after a multi-second credential
# manager round trip, a cold `merge-base --is-ancestor` walk or status scan
# raised TimeoutExpired and the verifier reported only that class name.
OFF_HOOK_LOCAL_GIT_SEC = 15.0
# Environment variables that hand a credential request to an interactive
# helper (an editor's askpass UI). Nothing on the hook or verifier path may
# wait for a person.
_ASKPASS_ENV = ('GIT_ASKPASS', 'SSH_ASKPASS')


class GitStepTimeout(RuntimeError):
    """A local Git step did not finish in its budget; the message names it."""


def git_env():
    """Non-interactive Git: no terminal, askpass or credential-manager prompt."""
    env = {key: value for key, value in os.environ.items()
           if key not in _ASKPASS_ENV and not key.startswith('VSCODE_GIT_ASKPASS')}
    env.update(GIT_TERMINAL_PROMPT='0', GCM_INTERACTIVE='never')
    env.setdefault('GIT_SSH_COMMAND', 'ssh -oBatchMode=yes -oConnectTimeout=10')
    return env


# `core.askPass=` (empty) stops a configured askpass program; credential.interactive
# is the Git Credential Manager's own switch.
GIT_NONINTERACTIVE_CONFIG = ('-c', 'core.askPass=', '-c', 'credential.interactive=false')


def git(root, *args, allowed=(0,)):
    limit = OFF_HOOK_LOCAL_GIT_SEC if eif_state.DEADLINE is None else 2.0
    timeout = remaining_timeout(limit)
    started = time.perf_counter()
    try:
        result = subprocess.run(['git', '--no-optional-locks', *GIT_NONINTERACTIVE_CONFIG, '-C', str(root), *args],
                                capture_output=True, encoding='utf-8', errors='strict', timeout=timeout,
                                stdin=subprocess.DEVNULL, env=git_env())
    except subprocess.TimeoutExpired as exc:
        raise GitStepTimeout(f'local `git {args[0]}` did not finish within {timeout:g}s; the repository may be '
                             'busy (another Git process, an index refresh or a file scanner)') from exc
    finally:
        eif_state._metric('git', (time.perf_counter() - started) * 1000)
    if result.returncode not in allowed:
        raise RuntimeError(f'git {args[0]} exited {result.returncode}: {result.stderr.strip()[:240]}')
    return result


_URL_USERINFO = re.compile(r'^([A-Za-z][A-Za-z0-9+.-]*://)[^/?#]*@')
NO_UPSTREAM_MESSAGE = ('No upstream branch and no single project remote to check. Push your own branch with an '
                       'upstream (git push -u origin <your-branch>); local refs are not remote evidence.')
NOT_ON_REMOTE_MESSAGE = ('The programme ledger commit is not in any branch of {remote}. Push your own branch '
                         '(git push -u {remote} <your-branch>), then rerun the verifier.')
REMOTE_HEADS_CAP = 256


def url_without_userinfo(url):
    return _URL_USERINFO.sub(r'\1', url.strip())


def sole_remote(root):
    """The remote a branch without upstream is proven against: the only one, else origin."""
    names = git(root, 'remote').stdout.split()
    if len(names) == 1:
        return names[0]
    return 'origin' if 'origin' in names else ''


def closure_context(root):
    """Local-only snapshot. URLs are hashed because they may contain credentials."""
    if not any((Path(root) / path).exists() for path in LEDGER):
        return None, (True, 'SESSION_CLOSURE_OK', 'no programme ledger')
    dirty = git(root, 'status', '--porcelain', '--untracked-files=all', '--', *LEDGER).stdout
    if dirty.strip():
        return None, (False, 'SESSION_COMMIT_REQUIRED', (
            'Commit the programme ledger with explicit paths before closing or starting unrelated work: '
            f'`git add {" ".join(LEDGER_STAGE)}` then '
            f'`git commit -m "<message>" -- {" ".join(LEDGER_STAGE)}`, each as one bare command from the '
            'project root and with no other path. The programme CLI writes all three; regenerate them with it if one is missing.'))
    commit = git(root, 'log', '-1', '--format=%H', '--', *LEDGER).stdout.strip()
    if not commit:
        return None, (False, 'SESSION_COMMIT_REQUIRED', 'Programme ledger has no committed history.')
    branch = git(root, 'symbolic-ref', '--short', 'HEAD', allowed=(0, 1)).stdout.strip()
    remote = remote_ref = ''
    if branch:
        remote = git(root, 'config', '--get', f'branch.{branch}.remote', allowed=(0, 1)).stdout.strip()
        remote_ref = git(root, 'config', '--get', f'branch.{branch}.merge', allowed=(0, 1)).stdout.strip()
    if not remote or remote == '.' or not remote_ref.startswith('refs/heads/'):
        # No upstream: a fresh cloud branch, or a detached HEAD. The verifier
        # then asks the project's remote itself (ls-remote, off-hook) whether
        # the ledger commit is already in one of its branches. Local
        # remote-tracking refs are still never evidence.
        remote, remote_ref = sole_remote(root), None
        if not remote:
            return None, (False, 'SESSION_PUSH_REQUIRED', NO_UPSTREAM_MESSAGE)
    url = git(root, 'remote', 'get-url', remote).stdout.strip()
    context = dict(root=os.path.normcase(str(Path(root).resolve())), ledger_commit=commit,
                   branch=branch or None, remote=remote, remote_ref=remote_ref,
                   # Userinfo (a cloud host's rotating access token) is not
                   # part of the remote's identity and must not change it.
                   remote_url_sha256=hashlib.sha256(url_without_userinfo(url).encode()).hexdigest())
    for name in ('.cursor/eif-runtime-policy.json', '.cursor/eif-runtime-manifest.json'):
        path = contained(root, name)
        context[name] = hashlib.sha256(path.read_bytes()).hexdigest() if path.exists() else None
    return context, None


def network_budget():
    value = float(os.environ.get('EIF_CLOSURE_NETWORK_SEC', '20'))
    if not math.isfinite(value) or not 1 <= value <= 120:
        raise ValueError('EIF_CLOSURE_NETWORK_SEC must be finite and between 1 and 120')
    return value


class _WindowsJob:
    """Kill only this verifier's owned tree, including on parent termination."""
    def __init__(self):
        import ctypes
        from ctypes import wintypes
        class Basic(ctypes.Structure):
            _fields_ = [('user', ctypes.c_int64), ('job_user', ctypes.c_int64),
                        ('flags', wintypes.DWORD), ('min_ws', ctypes.c_size_t),
                        ('max_ws', ctypes.c_size_t), ('active', wintypes.DWORD),
                        ('affinity', ctypes.c_size_t), ('priority', wintypes.DWORD),
                        ('scheduling', wintypes.DWORD)]
        class Extended(ctypes.Structure):
            _fields_ = [('basic', Basic), ('io', ctypes.c_uint64 * 6),
                        ('process_memory', ctypes.c_size_t), ('job_memory', ctypes.c_size_t),
                        ('peak_process', ctypes.c_size_t), ('peak_job', ctypes.c_size_t)]
        self.ctypes = ctypes
        self.kernel = ctypes.WinDLL('kernel32', use_last_error=True)
        self.kernel.CreateJobObjectW.argtypes = [ctypes.c_void_p, wintypes.LPCWSTR]
        self.kernel.CreateJobObjectW.restype = wintypes.HANDLE
        self.kernel.SetInformationJobObject.argtypes = [wintypes.HANDLE, ctypes.c_int, ctypes.c_void_p, wintypes.DWORD]
        self.kernel.SetInformationJobObject.restype = wintypes.BOOL
        self.kernel.AssignProcessToJobObject.argtypes = [wintypes.HANDLE, wintypes.HANDLE]
        self.kernel.AssignProcessToJobObject.restype = wintypes.BOOL
        self.kernel.CloseHandle.argtypes = [wintypes.HANDLE]
        self.kernel.CloseHandle.restype = wintypes.BOOL
        self.handle = self.kernel.CreateJobObjectW(None, None)
        if not self.handle:
            raise ctypes.WinError(ctypes.get_last_error())
        info = Extended()
        info.basic.flags = 0x2000  # JOB_OBJECT_LIMIT_KILL_ON_JOB_CLOSE; no breakaway.
        if not self.kernel.SetInformationJobObject(self.handle, 9, ctypes.byref(info), ctypes.sizeof(info)):
            error = ctypes.WinError(ctypes.get_last_error())
            self.close()
            raise error

    def assign(self, process):
        if not self.kernel.AssignProcessToJobObject(self.handle, int(process._handle)):
            raise self.ctypes.WinError(self.ctypes.get_last_error())

    def close(self):
        if self.handle:
            if not self.kernel.CloseHandle(self.handle):
                raise self.ctypes.WinError(self.ctypes.get_last_error())
            self.handle = None


class RemoteUnavailable(RuntimeError):
    """The remote could not answer; the message is the plain reason."""


_REMOTE_AUTH = re.compile(r'(?i)terminal prompts disabled|could not read (?:username|password)|unable to get (?:username|password)|authentication failed|'
                          r'permission denied \(publickey|access denied|repository not found|returned error: 40[13]|'
                          r'host key verification failed')
_REMOTE_UNREACHABLE = re.compile(r'(?i)could not resolve host|failed to connect|connection (?:refused|timed out|reset)|'
                                 r'network is unreachable|no route to host|unable to access|could not read from remote|'
                                 r'operation timed out|ssl|proxy|does not appear to be a git repository|no such file')
_URL_USERINFO = re.compile(r'(?i)([a-z][a-z0-9+.-]*://)[^/@\s]+@')


def _remote_reason(remote, returncode, stderr):
    """Plain reason for a failed ls-remote; credentials and URLs never echoed."""
    text = _URL_USERINFO.sub(r'\1***@', stderr or '')
    first = next((line.strip() for line in text.splitlines() if line.strip()), '')
    detail = redact_command(first, limit=200)
    if _REMOTE_AUTH.search(text):
        return (f'origin credentials unavailable without a prompt: remote "{remote}" asked for authentication. '
                'Sign in once outside the agent (for example run `git ls-remote` in a terminal), then retry the '
                f'verifier. Git said: {detail}')
    if _REMOTE_UNREACHABLE.search(text):
        return f'origin unreachable: remote "{remote}" could not be reached. Git said: {detail}'
    return f'origin check failed: `git ls-remote` exited {returncode}. Git said: {detail or "(nothing)"}'


def network_git(root, *args):
    """Off-hook only. File output avoids untimed pipe drainage on Windows.

    On timeout terminate the owned process tree with bounded cleanup. No fetch,
    stage, commit, push, interactive stdin, or inherited hook output handles.
    Git runs with no terminal, askpass or credential-manager prompt, and a
    stalled transfer is cut by the budget. A failure raises RemoteUnavailable
    with a plain reason (unreachable, credentials, timeout), never a bare
    exception class name.
    """
    budget = network_budget()
    deadline = time.monotonic() + budget
    # ls-remote ... -- <remote> <ref>: the remote name, for the reason text only.
    remote = args[-2] if len(args) >= 2 else 'origin'
    directory = contained(root, '.eif/runtime-session')
    directory.mkdir(parents=True, exist_ok=True)
    env = git_env()
    options = {'creationflags': subprocess.CREATE_NO_WINDOW} if os.name == 'nt' else {'start_new_session': True}
    low_speed = str(max(1, int(budget)))
    with tempfile.TemporaryFile(dir=directory) as output, tempfile.TemporaryFile(dir=directory) as errors:
        job = _WindowsJob() if os.name == 'nt' else None
        proc = None
        timed_out = False
        try:
            command = ['git', '--no-optional-locks', *GIT_NONINTERACTIVE_CONFIG,
                       '-c', 'http.lowSpeedLimit=1', '-c', f'http.lowSpeedTime={low_speed}',
                       '-C', str(root), *args]
            if job:
                # The isolated stdlib wrapper cannot launch Git until the job
                # assignment succeeds. This closes the child-spawn race without
                # suspended-thread/private Windows resume APIs.
                wrapper = ('import subprocess,sys; '
                           'go=sys.stdin.buffer.read(1); '
                           'sys.exit(subprocess.call(sys.argv[1:], stdin=subprocess.DEVNULL) if go==b"1" else 1)')
                command = [sys.executable, '-I', '-B', '-c', wrapper, *command]
            proc = subprocess.Popen(command, stdin=subprocess.PIPE if job else subprocess.DEVNULL,
                                    stdout=output, stderr=errors, env=env, **options)
            if job:
                try:
                    job.assign(proc)
                    proc.stdin.write(b'1')
                    proc.stdin.flush()
                finally:
                    proc.stdin.close()
            try:
                proc.wait(timeout=max(0, deadline - time.monotonic()))
            except subprocess.TimeoutExpired:
                timed_out = True
        finally:
            if job:
                job.close()
            elif proc:
                try:
                    os.killpg(proc.pid, signal.SIGKILL)
                except ProcessLookupError:
                    pass
            if proc and proc.poll() is None:
                proc.kill()
            if proc:
                try:
                    proc.wait(timeout=0.5)
                except subprocess.TimeoutExpired:
                    pass
        if timed_out:
            raise RemoteUnavailable(
                f'origin unreachable: remote "{remote}" gave no answer within {budget:g}s (network, proxy or a '
                'credential helper waiting for input). Check connectivity outside the agent, then retry the verifier.')
        if proc.returncode not in (0, 2):
            errors.seek(0)
            raise RemoteUnavailable(_remote_reason(remote, proc.returncode,
                                                   errors.read(64 * 1024).decode('utf-8', errors='replace')))
        output.seek(0)
        raw = output.read(1024 * 1024 + 1)
        if len(raw) > 1024 * 1024:
            raise ValueError('remote response exceeds closure output limit')
        return raw.decode('utf-8', errors='strict')


def _closure_check_any_branch(root, context):
    """No upstream: the ledger commit must be in a branch the remote reports now.

    Evidence is the remote's own answer (ls-remote, off-hook, bounded), never a
    local remote-tracking ref. A remote head counts only when its commit is
    present locally and the ledger commit is its ancestor; the remote's default
    branch (HEAD) is tried first. A fresh clone of a pushed commit passes
    without any push. New ledger commits are on no remote branch until the
    agent pushes them, so closure after new work still needs a real push.
    """
    # Only HEAD and branches: tags (or any other ref namespace) are neither
    # asked for nor counted, and cannot fill the bounded response.
    output = network_git(root, 'ls-remote', '--', context['remote'], 'HEAD', 'refs/heads/*')
    heads, default = [], []
    for line in output.splitlines():
        parts = line.split()
        if len(parts) != 2 or not re.fullmatch(r'[0-9a-f]{40}(?:[0-9a-f]{24})?', parts[0]):
            continue
        if parts[1] == 'HEAD':
            default.append(parts[0])
        elif parts[1].startswith('refs/heads/'):
            heads.append(parts[0])
    seen = set()
    for sha in default + heads:
        if sha in seen:
            continue
        seen.add(sha)
        if len(seen) > REMOTE_HEADS_CAP:
            break
        # 0: ancestor; 1: not an ancestor; 128: commit unknown locally (no proof).
        if git(root, 'merge-base', '--is-ancestor', context['ledger_commit'], sha, allowed=(0, 1, 128)).returncode == 0:
            current, failure = closure_context(root)
            if failure or current != context:
                return False, 'SESSION_CLOSURE_REQUIRED', 'Git or runtime context changed during verification; request a new proof.'
            return True, 'SESSION_CLOSURE_OK', f'ledger_commit={context["ledger_commit"]}; verified_remote_head={sha}; no upstream'
    return False, 'SESSION_PUSH_REQUIRED', NOT_ON_REMOTE_MESSAGE.format(remote=context['remote'])


def closure_check(root, context=None):
    """Explicit off-hook proof; remote-tracking refs are never push evidence."""
    try:
        if context is None:
            context, result = closure_context(root)
            if result:
                return result
        if context['remote_ref'] is None:
            return _closure_check_any_branch(root, context)
        output = network_git(root, 'ls-remote', '--exit-code', '--', context['remote'], context['remote_ref'])
        matches = [line.split()[0] for line in output.splitlines()
                   if len(line.split()) == 2 and line.split()[1] == context['remote_ref']]
        branch = context['remote_ref'][len('refs/heads/'):]
        local = context['ledger_commit']
        if not matches:
            return False, 'SESSION_PUSH_REQUIRED', (
                f'local commit not on origin: push required ({context["remote"]}/{branch} does not exist yet; '
                f'push {local[:12]}).')
        if len(matches) != 1 or not re.fullmatch(r'[0-9a-f]{40}(?:[0-9a-f]{24})?', matches[0]):
            return False, 'SESSION_PUSH_REQUIRED', 'The configured remote branch is ambiguous.'
        remote_head = matches[0]
        if remote_head != local:
            # A remote head that is not in this repository cannot contain the
            # local commit as far as we can prove; say so instead of walking.
            known = git(root, 'cat-file', '-e', f'{remote_head}^{{commit}}', allowed=(0, 1, 128))
            if known.returncode:
                return False, 'SESSION_PUSH_REQUIRED', (
                    f'origin has commits this repository does not have: {context["remote"]}/{branch} is at '
                    f'{remote_head[:12]}. Fetch and reconcile, then push {local[:12]}.')
            ancestor = git(root, 'merge-base', '--is-ancestor', local, remote_head, allowed=(0, 1, 128))
            if ancestor.returncode:
                return False, 'SESSION_PUSH_REQUIRED', (
                    f'local commit not on origin: push required ({local[:12]} is not in '
                    f'{context["remote"]}/{branch} at {remote_head[:12]}).')
        current, failure = closure_context(root)
        if failure or current != context:
            return False, 'SESSION_CLOSURE_REQUIRED', 'Git or runtime context changed during verification; request a new proof.'
        return True, 'SESSION_CLOSURE_OK', f'ledger_commit={context["ledger_commit"]}; verified_remote_head={remote_head}'
    except (RemoteUnavailable, GitStepTimeout) as exc:
        return False, 'SESSION_GIT_FAILURE', f'Cannot verify Git closure: {exc}'
    except (OSError, ValueError, RuntimeError, subprocess.SubprocessError) as exc:
        return False, 'SESSION_GIT_FAILURE', f'Cannot verify Git closure: {type(exc).__name__}; retry the verifier after checking Git connectivity/configuration.'


def request_message(path, request):
    return ('Remote closure proof pending. Run from the project root, subject to shell policy: '
            f'python -B .cursor/hooks/eif_guard.py --verify-closure {path.stem} {request["id"]}. '
            'Reads and policy-permitted recovery remain available; do not claim closure yet.')





def operator_equivalent(root, path, original_event, successful_event):
    """Caller is an explicit operator CLI, never a tool-hook payload.

    Review both original and successful events. The original failed action identity,
    exact tool, target/cwd and success exit code must match. A non-identical Shell
    command only counts when the external reviewed operator supplies both events;
    the hook records no raw contents, only fingerprints/digests and rationale id.
    """
    new_type = action(successful_event)[0]
    success_events = {'postToolUse', 'afterMCPExecution'} if new_type.startswith('MCP:') else {'postToolUse'}
    if (fingerprint(original_event) == fingerprint(successful_event)
            or successful_event.get('hook_event_name') not in success_events):
        return 'ORIGINAL_MATCH_OR_SUCCESS_CALLBACK_INVALID'
    if (new_type == 'Shell' and not successful_output('Shell', successful_event)) or reported_error(successful_event):
        return 'OPERATOR_RESULT_NOT_SUCCESS'
    old_tool, old_action = action(original_event)
    new_tool, new_action = action(successful_event)
    if old_tool != new_tool or not failure_tracked(old_tool):
        return 'OPERATOR_TOOL_MISMATCH'
    if conversation(original_event) != conversation(successful_event):
        return 'OPERATOR_SESSION_MISMATCH'
    if (conversation(original_event) != path.stem and __import__('hashlib').sha256(conversation(original_event).encode('utf-8')).hexdigest() != path.stem) or fingerprint(original_event) == fingerprint(successful_event):
        return 'OPERATOR_SESSION_MISMATCH'
    if old_tool == 'Shell':
        if not old_action.get('command') or not isinstance(old_action.get('command'), str) or not new_action.get('command'):
            return 'OPERATOR_COMMAND_INVALID'
        if old_action.get('cwd') != new_action.get('cwd'):
            return 'OPERATOR_CWD_CHANGED'
    elif old_tool.startswith('MCP:'):
        pass  # same MCP tool and session; the operator reviewed the external system
    elif not old_action.get('file_path') or old_action.get('file_path') != new_action.get('file_path'):
        return 'OPERATOR_TARGET_CHANGED'
    with file_lock(path.with_suffix('.lock')):
        state = read_state(path)
        matches = [item for key in ('retry', 'unresolved') for item in state.get(key, [])
                   if item['fingerprint'] == fingerprint(original_event) and not item.get('retired')]
        live = [x for x in state.get('unresolved',[]) if x in matches]
        if live: matches = live
        if len(matches) != 1:
            return 'NO_UNIQUE_MATCHING_OBLIGATION'
        log_text = (root / '.eif/runtime-events.jsonl').read_text(encoding='utf-8') if (root / '.eif/runtime-events.jsonl').is_file() else ''
        if not successful_event.get('digest') or successful_event['digest'] not in log_text:
            return 'OPERATOR_SUCCESS_EVIDENCE_NOT_AUDITED'
        item = matches[0]
        item['retired'] = True
        item['resolution'] = 'REVIEWED_OPERATOR_EQUIVALENT'
        item['equivalence'] = {
            'old_action_sha256': hashlib.sha256(json.dumps(old_action, sort_keys=True).encode('utf-8')).hexdigest(),
            'new_action_sha256': hashlib.sha256(json.dumps(new_action, sort_keys=True).encode('utf-8')).hexdigest(),
            'successful_output_sha256': hashlib.sha256(json.dumps(output(successful_event),
                sort_keys=True).encode('utf-8')).hexdigest(),
        }
        log_resolution(root, path, item, 'OPERATOR_EQUIVALENT',
                       'two-event external review; target/cwd bound, successful digest retained')
        atomic_json(path, state)
    return 'EQUIVALENT_SUCCESS_RECORDED'


def lean_note(root, data, inspect=False, ran=True):
    """Session record for a call under the lean profile: (ready, code, message).

    Nothing here can stop the call, so it does not inspect Git (six processes)
    per call: it reports the state found at the last boundary and records that
    work happened since. With `inspect`, the first call that is not a read, in a
    session whose host sent no sessionStart, makes that boundary. The
    state file is also what an operator grant is written into, so a refused call
    (`ran=False`) makes one too, but counts as no work.
    """
    if conversation(data) == 'unknown':
        return True, '', ''
    path = state_path(root, data)
    with file_lock(path.with_suffix('.lock')):
        state = read_state(path)
        source = identity_source(data) if no_grant_session(data) else state.get('identity_source')
        first = (inspect and not state.get('started') and int(state.get('boundary_tried') or 0) < 3 and not recovery_action(data))
        # A read, or the closure check itself, is no work that needs another closure.
        works = ran and state.get('closure_activity') is not True and not recovery_action(data)
        if works or not path.is_file() or source != state.get('identity_source') or first:
            if works or first:
                state['closure_activity'] = True
            if source:
                state['identity_source'] = source
            if first:       # at most three times when the inspection runs out of time
                state['boundary_tried'] = int(state.get('boundary_tried') or 0) + 1
            atomic_json(path, state)
    if first:
        return boundary(root, data, quarantined=True)
    receipt, request = state.get('closure_receipt') or {}, state.get('closure_request') or {}
    if state.get('closure_required') and not (request and receipt.get('request') == request.get('id')):
        reason = state.get('closure_reason') or 'SESSION_CLOSURE_REQUIRED'
        return False, reason, f'{reason} recorded at the last session boundary; closing the session still needs it'
    return True, '', ''


def pre_check(root, data):
    # Legacy v1 queue entries are quarantined, never enforced. Unresolved
    # executed failures gate only closure (boundary at stop/sessionEnd and
    # verify_request), never ordinary repair work in this or another session.
    legacy_denials(root, data)
    if recovery_action(data):
        return True, '', ''
    path = state_path(root, data)
    with file_lock(path.with_suffix('.lock')):
        state = read_state(path)
    if not state.get('started') or state.get('closure_protocol') != 2 or state['closure_required']:
        if (pool_session(data) and state.get('started') and state.get('closure_protocol') == 2
                and state.get('closure_request')):
            # BACKLOG-236: the anonymous lean pool's closure gate is advisory, so
            # re-inspecting Git (six git processes) on every pool call cannot
            # change the decision; under parallel lanes it pushed hooks past the
            # 10 s host timeout. Report the state recorded at the pool's last
            # boundary; stop/sessionEnd still run the full boundary.
            reason = state.get('closure_reason') or 'SESSION_CLOSURE_REQUIRED'
            return False, reason, (f'{reason} recorded at the anonymous pool\'s last boundary; '
                                   'not re-inspected per call (closure is advisory for the pool).')
        result = boundary(root, data, quarantined=True)
        if not result[0]:
            return result
    with file_lock(path.with_suffix('.lock')):
        state = read_state(path)
        # Re-read under the lock; rewrite (fsync + replace) only when the flag
        # actually changes. Equal state is not written again.
        if state.get('closure_activity') is not True:
            state['closure_activity'] = True
            atomic_json(path, state)
    return True, '', ''


def boundary(root, data, quarantined=False):
    """quarantined=True: the caller ran legacy_denials() for this event already."""
    path = state_path(root, data)
    if not quarantined:
        legacy_denials(root, data)
    failed = unresolved(root, data)
    if failed and data.get('hook_event_name') in {'stop', 'sessionEnd'}:
        return False, 'SESSION_RETRY_REQUIRED', (
            f'{len(failed)} actual executed-mutation failure(s) unresolved: no closure or success '
            'is claimed. Exact success or reviewed external equivalent resolution is required; '
            'other sessions and continued repair attempts are not blocked.')
    try:
        context, result = closure_context(root)
    except (OSError, ValueError, RuntimeError, subprocess.SubprocessError):
        context, result = None, (False, 'SESSION_GIT_FAILURE', 'Local Git closure inspection failed; repair Git and retry.')
    with file_lock(path.with_suffix('.lock')):
        state = read_state(path)
        before = json.dumps(state, sort_keys=True)
        if no_grant_session(data):
            # tools/session_grant.py refuses a grant for this session.
            state['identity_source'] = identity_source(data)
        phase = 'close' if data.get('hook_event_name') in {'stop', 'sessionEnd'} else state.get('closure_phase', 'start')
        if data.get('hook_event_name') == 'sessionStart':
            phase = 'start'
        request = state.get('closure_request')
        # A request (and its receipt) proves one Git/runtime context for this
        # session. Ordinary work since the last boundary needs a fresh close
        # proof; a phase flip alone (resume/compact sessionStart after stop,
        # or stop after a start with no work) changes nothing that was proven,
        # so it must not supersede the id the agent was told to verify.
        fresh = (not request or request.get('context') != context
                 or (phase == 'close' and state.get('closure_activity')))
        if fresh:
            request = dict(id=uuid.uuid4().hex, context=context)
            state['closure_request'] = request
            state.pop('closure_receipt', None)
        state['closure_phase'] = phase
        # sessionStart/resume must not forget work that still needs a close
        # proof, and must not mint a new request id: that superseded the
        # command the agent was told to run ("Closure request is absent or
        # superseded") on a fresh session that had not changed the ledger.
        # Only the close phase consumes the activity flag.
        if phase == 'close' or not state.get('closure_activity'):
            state['closure_activity'] = False
        if result is None:
            receipt = state.get('closure_receipt') or {}
            if receipt.get('request') == request['id'] and receipt.get('context') == context:
                result = (True, 'SESSION_CLOSURE_OK', receipt['message'])
            else:
                result = (False, 'SESSION_CLOSURE_REQUIRED', request_message(path, request))
        state['started'] = True
        state['closure_protocol'] = 2
        state['closure_required'] = not result[0]
        state['closure_reason'] = result[1]
        if json.dumps(state, sort_keys=True) != before or not path.exists():
            atomic_json(path, state)
    return result


def verify_request(root, key, request_id):
    """One explicit verifier per project; hooks never take its network lock."""
    if not re.fullmatch('[0-9a-f]{64}', key) or not re.fullmatch('[0-9a-f]{32}', request_id):
        raise ValueError('invalid closure request identifier')
    path = contained(root, f'.eif/runtime-session/{key}.json')
    try:
        with file_lock(contained(root, '.eif/runtime-session/closure-verifier.lock'), timeout=0.01):
            with file_lock(path.with_suffix('.lock')):
                state = read_state(path)
                request = state.get('closure_request') or {}
                open_debt = sum(1 for x in state.get('unresolved', []) if not x.get('retired'))
                if open_debt and not pool_state(key, state):
                    return False, 'SESSION_RETRY_REQUIRED', 'Executed mutation failure is unresolved; closure verification refused.'
            result = _verify_held(root, path, state, request, request_id)
    except TimeoutError:
        return False, 'SESSION_CLOSURE_REQUIRED', 'Closure verifier or state is busy; retry later. Reads remain available.'
    if open_debt:
        # Only the pool reaches here with debt (BACKLOG-232): reported, never refused.
        result = (result[0], result[1], result[2] + (
            f' Advisory: {open_debt} executed-mutation failure(s) unresolved in the shared '
            'anonymous lean pool are reported, not enforced (BACKLOG-232); this proves Git '
            'closure only, not that those commands left no partial change.'))
    return result


def _verify_held(root, path, state, request, request_id):
    """The rest of verify_request, after the debt check; the caller holds the verifier lock."""
    if request.get('id') != request_id or not request.get('context'):
        return False, 'SESSION_CLOSURE_REQUIRED', 'Closure request is absent or superseded; retry the initiating hook.'
    current, failure = closure_context(root)
    if failure or current != request['context']:
        return False, 'SESSION_CLOSURE_REQUIRED', 'Closure context changed; retry the initiating hook.'
    receipt = state.get('closure_receipt') or {}
    if receipt.get('request') == request_id and receipt.get('context') == current:
        return True, 'SESSION_CLOSURE_OK', receipt['message']
    result = closure_check(root, current)
    with file_lock(path.with_suffix('.lock')):
        state = read_state(path)
        if (state.get('closure_request') or {}).get('id') != request_id:
            return False, 'SESSION_CLOSURE_REQUIRED', 'Closure request superseded during verification.'
        state['closure_verification'] = dict(code=result[1], at=time.time())
        if result[0]:
            state['closure_receipt'] = dict(request=request_id, context=current,
                                           verified_at=time.time(), message=result[2])
        # Only the hook consuming a matching receipt clears the gate.
        atomic_json(path, state)
    return result


