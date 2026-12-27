"""Read shell text as the simple commands it would run (lean profile only).

The lean profile blocks six harms and nothing else, so it has to know what a
command DOES, not which words it contains. This module turns one shell string
into `Command` records: the program and its arguments as the shell would pass
them, where its output goes, what it reads on stdin and which directory it
runs in. Wrappers and disguises are opened: `bash -c`, `powershell -Command`
and -EncodedCommand, `cmd /c`, `eval`, `iex`, subshells, `$( )`, here-documents
piped into a shell, base64 text decoded into a shell, xargs, `find -exec`,
Start-Process, env/timeout/sudo, same-command variables and scripts that the
same command wrote a moment earlier.

Text that is only data (a commit message, a search pattern, a script written
to a file and not run) is never a command and never a path.

This is not containment. A program that decides at run time what to do is
outside its view; the guard says so in its own docstring.
"""
from __future__ import annotations
import base64, binascii, os, re, tempfile
from pathlib import Path

MAX_DEPTH = 8
MAX_COMMANDS = 2000
SHOWS = frozenset('cat echo ls head tail grep rg egrep fgrep printf stat wc test [ dir type get-content get-item get-childitem test-path write-host write-output select-string basename dirname file'.split())
UNKNOWN = '\x00'          # an expansion this module cannot show
LOOP = '\x03'
LOOP_MARK = re.compile('\x03[^\x03]+\x03')
SCRATCH = '\x01'          # the output of mktemp: a fresh path in the temp folder

SHELLS = frozenset({'bash', 'sh', 'zsh', 'dash', 'ksh', 'ash', 'fish'})
POWERSHELLS = frozenset({'powershell', 'pwsh'})
PYTHONS = re.compile(r'^(?:python|python\d(?:\.\d+)?|pythonw|py|pypy\d?)$')
NODES = frozenset({'node', 'nodejs', 'deno', 'bun', 'tsx', 'ts-node'})
OTHER_CODE = {'perl': ('-e', '-E'), 'ruby': ('-e',), 'php': ('-r',)}

# wrapper -> options that take a value. The wrapped command follows.
WRAPPERS = {
    'env': {'-u', '--unset', '-C', '--chdir', '-S', '--split-string'}, 'sudo': {'-u', '-g', '-h', '-p', '-C', '-D'},
    'doas': {'-u', '-C'}, 'command': set(), 'exec': {'-a'}, 'time': {'-f', '-o', '--format', '--output'},
    'nice': {'-n', '--adjustment'}, 'ionice': {'-c', '-n', '-p'}, 'nohup': set(), 'builtin': set(), 'call': set(),
    'timeout': {'-s', '--signal', '-k', '--kill-after'}, 'gtimeout': {'-s', '-k'}, 'stdbuf': {'-i', '-o', '-e'},
    'setsid': set(), 'winpty': set(), 'busybox': set(), 'then': set(), 'do': set(), 'else': set(), 'elif': set(),
    'if': set(), 'while': set(), 'until': set(), '!': set(), 'uv': set(), 'poetry': set(), 'pipenv': set(),
    'pdm': set(), 'hatch': set(), 'coproc': set(), 'chronic': set(), 'unbuffer': set(), 'catchsegv': set(),
}
RUNNERS = frozenset({'uv', 'poetry', 'pipenv', 'pdm', 'hatch'})   # only `<runner> run <command>`
RUNNER_VALUES = frozenset('''-p --python --project --directory --with --with-editable --with-requirements --extra --group --only-group --no-group
--env-file --package --index --index-url --default-index -i --extra-index-url -C -P --config-file --cache-dir --refresh-package'''.split())
ASSIGN = re.compile(r'^([A-Za-z_][A-Za-z0-9_]*)(\+?)=(.*)$', re.S)
KEYWORDS = frozenset({'fi', 'done', 'esac', '{', '}', 'in', ';;'})
WINDOWS = os.name == 'nt'


# [Text.Encoding]::UTF8.GetString([Convert]::FromBase64String('...')) is the text it holds.
PS_DECODE = re.compile(r'''(?ix)\[(?:System\.)?Text\.Encoding\]::(\w+)\.GetString\(\s*
    \[(?:System\.)?Convert\]::FromBase64String\(\s*(['"])([A-Za-z0-9+/=\s]+)\2\s*\)\s*\)''')


def _ps_decoded(m):
    try:
        raw = base64.b64decode(re.sub(r'\s', '', m.group(3)) + '==')
        text = raw.decode('utf-16-le' if m.group(1).casefold() == 'unicode' else 'utf-8', 'replace')
    except (binascii.Error, ValueError):
        return m.group(0)
    return "'" + text.replace("'", "''") + "'"


class Word(str):
    """A shell word after quote removal. `dyn`: part of it is not known.
    `lit`: it was wholly quoted, so it cannot be an operator or keyword."""
    dyn = False
    lit = False
    glob = False
    more = False            # PowerShell: a comma follows, so the next word is the same argument


def word(text, dyn=False, lit=False, glob=False):
    w = Word(text)
    w.dyn, w.lit, w.glob = dyn or UNKNOWN in text, lit, glob
    return w


class Command:
    __slots__ = ('words', 'redirs', 'stdin', 'base', 'env', 'dialect', 'text', 'piped', 'producers', 'fed', 'vars')

    def __init__(self, words, redirs, base, dialect, env=None, text='', stdin=None, piped=False, producers=()):
        self.words, self.redirs, self.base, self.dialect = words, redirs, base, dialect
        self.env, self.text, self.stdin, self.piped = env or {}, text, stdin, piped
        self.producers = list(producers)
        self.vars = {}
        self.fed = False

    @property
    def prog(self):
        return program(self.words[0]) if self.words else ''

    def __repr__(self):
        return f'<{" ".join(self.words)!r} redirs={self.redirs} base={self.base}>'


class Code:
    """Inline program text: a language name, its source, its directory and arguments."""
    __slots__ = ('lang', 'text', 'base', 'env', 'args')

    def __init__(self, lang, text, base, env=None, args=()):
        self.lang, self.text, self.base, self.env, self.args = lang, text, base, env or {}, list(args)


def program(token):
    name = re.split(r'[\\/]', str(token).strip())[-1].casefold()
    return re.sub(r'\.(?:exe|cmd|bat|com|ps1)$', '', name)


# --- tokenizer --------------------------------------------------------------

_PLAIN = {
    'bash': re.compile(r'''[^\s\\'"`$;&|<>(){}#\r\n]+'''),
    'ps': re.compile(r'''[^\s'"`$;&|<>(){}#@,\r\n]+'''),
    'cmd': re.compile(r'''[^\s"^%&|<>()\r\n]+'''),
}
_ANSI = {'n': '\n', 't': '\t', 'r': '\r', '\\': '\\', "'": "'", '"': '"', 'a': '\a', 'b': '\b', 'e': '\x1b', '0': '\0'}


def _match_paren(text, i, dialect, opener='(', closer=')'):
    """Index just past the closer matching the opener at text[i-1]; quotes respected."""
    depth, n = 1, len(text)
    while i < n:
        c = text[i]
        if c == "'":
            j = text.find("'", i + 1)
            i = n if j < 0 else j + 1
            continue
        if c == '"':
            i += 1
            while i < n and text[i] != '"':
                if (text[i] == '\\' and dialect == 'bash') or (text[i] == '`' and dialect == 'ps'):
                    i += 1
                elif text.startswith('$(', i):
                    i = _match_paren(text, i + 2, dialect) - 1
                i += 1
            i += 1
            continue
        if (c == '\\' and dialect == 'bash') or (c == '`' and dialect == 'ps'):
            i += 2
            continue
        if c == opener:
            depth += 1
        elif c == closer:
            depth -= 1
            if depth == 0:
                return i + 1
        i += 1
    return n


class Reader:
    """One pass over shell text; emits Command and Code through `sink`."""

    def __init__(self, dialect, base, variables=None, files=None, depth=0, sink=None):
        self.dialect, self.base, self.depth = dialect, base, depth
        self.vars = variables if variables is not None else {}
        self.files = files if files is not None else {}      # path text -> body written by this command
        self.sink = sink if sink is not None else []
        self.folders = []           # pushd
        self.previous = None        # cd -

    # -- expansions --

    def get(self, name, default=None):
        """A variable as this shell knows it. Bash names differ by case; in PowerShell
        $x and $env:x are two variables; 'env:' keys carry values between shells."""
        low = str(name).casefold()
        if self.dialect == 'bash':
            return self.vars.get(name, self.vars.get('ENV:' + low, default))
        if self.dialect == 'cmd':
            low = 'env:' + low.removeprefix('env:')
        return self.vars.get(low, default)

    def put(self, name, value, env=False):
        low = str(name).casefold()
        if self.dialect == 'bash':
            self.vars[name] = self.vars['env:' + low] = value
        elif self.dialect == 'cmd' or env:
            self.vars['env:' + low] = self.vars['ENV:' + low] = value
        else:
            self.vars[low] = value

    def variable(self, name):
        low = name.casefold()
        known = self.get(name)
        if known is not None:
            return known
        if low.startswith('env:'):
            low, name = low[4:], name[4:]
        if low == 'oldpwd' and self.previous is not None:
            return str(self.previous)
        if low in {'pwd', 'oldpwd'}:
            return str(self.base) if self.base is not None else UNKNOWN
        if low == 'null':
            return '$null'
        if low in {'true', 'false'}:
            return low
        value = os.environ.get(name)
        if value is None and low == 'home':
            value = os.path.expanduser('~')
        if value is None and low in {'tmpdir', 'tmp', 'temp'}:
            value = tempfile.gettempdir()
        return UNKNOWN if value is None else value

    def substitution(self, inner, feeds=True):
        """Record the commands inside $( ); return what they are known to print."""
        reader = Reader(self.dialect, self.base, dict(self.vars), self.files, self.depth + 1, self.sink)
        start = len(self.sink)
        reader.run(inner)
        made = [c for c in self.sink[start:] if isinstance(c, Command)]
        return known_output(made[-1], self) if made else ''

    def expand_dollar(self, text, i):
        """text[i] == '$'. Return (value, next index)."""
        n = len(text)
        if text.startswith('$((', i) and self.dialect == 'bash':
            return UNKNOWN, _match_paren(text, i + 2, self.dialect)
        if text.startswith('$(', i):
            end = _match_paren(text, i + 2, self.dialect)
            value = self.substitution(text[i + 2:end - 1])
            return (UNKNOWN if value is None else value.rstrip('\r\n')), end
        if text.startswith('${', i):
            end = text.find('}', i)
            if end < 0:
                return UNKNOWN, n
            body = text[i + 2:end]
            if re.fullmatch(r'[A-Za-z_][\w:]*', body):
                return self.variable(body), end + 1
            m = re.fullmatch(r'([A-Za-z_]\w*):?[-=](.*)', body, re.S)
            if m:
                value = self.get(m.group(1), os.environ.get(m.group(1)))
                return (value if value else m.group(2)), end + 1
            m = re.fullmatch(r'([A-Za-z_]\w*)(%%?|##?)([^{}$`*?\[]*)(\*?)', body)
            if m:
                value = self.variable(m.group(1))
                if UNKNOWN in value:
                    return UNKNOWN, end + 1
                cut, star = m.group(3), m.group(4)
                if m.group(2)[0] == '%':
                    at = (value.find(cut) if m.group(2) == '%%' else value.rfind(cut)) if star else (
                        len(value) - len(cut) if value.endswith(cut) else -1)
                    return (value[:at] if at >= 0 else value), end + 1
            return UNKNOWN, end + 1
        m = re.compile(r'\$(?:env:)?[A-Za-z_]\w*', re.I).match(text, i)
        if m:
            return self.variable(m.group(0)[1:]), m.end()
        if i + 1 < n and (text[i + 1] in '?$!#*@-_' or text[i + 1].isdigit()):
            name = text[i + 1]
            if self.dialect == 'ps' and name == '_':
                return self.vars.get('_', UNKNOWN), i + 2
            return self.vars.get(name, UNKNOWN), i + 2
        return '$', i + 1

    # -- words --

    def read_double(self, text, i):
        """Inside double quotes from text[i]; return (value, index past the quote)."""
        out, n = [], len(text)
        esc = {'bash': '\\', 'ps': '`', 'cmd': None}[self.dialect]
        while i < n:
            c = text[i]
            if c == '"':
                if self.dialect in {'ps', 'cmd'} and text.startswith('""', i):
                    out.append('"')
                    i += 2
                    continue
                return ''.join(out), i + 1
            if c == esc and i + 1 < n:
                nxt = text[i + 1]
                if esc == '\\' and nxt not in '$`"\\\n':
                    out.append(c)
                    i += 1
                    continue
                if nxt == '\n':
                    pass
                elif esc == '`':
                    out.append({'n': '\n', 't': '\t', 'r': '\r', '0': '\0'}.get(nxt, nxt))
                else:
                    out.append(nxt)
                i += 2
                continue
            if c == '$' and self.dialect != 'cmd':
                value, i = self.expand_dollar(text, i)
                out.append(value)
                continue
            if c == '`' and self.dialect == 'bash':
                end = text.find('`', i + 1)
                end = n if end < 0 else end
                value = self.substitution(text[i + 1:end])
                out.append(UNKNOWN if value is None else value.rstrip('\n'))
                i = end + 1
                continue
            if c == '%' and self.dialect == 'cmd':
                value, i = self.expand_percent(text, i)
                out.append(value)
                continue
            j = i + 1
            while j < n and text[j] not in '"$`\\%':
                j += 1
            out.append(text[i:j])
            i = j
        return ''.join(out), n

    def expand_percent(self, text, i):
        m = re.compile(r'%([A-Za-z_][\w()]*)(?::[^%]*)?%').match(text, i)
        if m:
            return self.variable(m.group(1)), m.end()
        m = re.compile(r'%%?[~\w]+').match(text, i)
        return (UNKNOWN, m.end()) if m else ('%', i + 1)

    def run(self, text):
        if self.depth > MAX_DEPTH or len(self.sink) > MAX_COMMANDS:
            self.sink.append(Command([word(UNKNOWN)], [], self.base, self.dialect, text='nesting too deep'))
            return
        if self.dialect == 'bash':
            text = text.replace('\\\r\n', '').replace('\\\n', '')
        elif self.dialect == 'cmd':
            text = text.replace('^\r\n', '').replace('^\n', '')
        elif self.dialect == 'ps':
            text = PS_DECODE.sub(_ps_decoded, text)
            text = re.sub(r'<#.*?#>', ' ', re.sub(r'`\r?\n', ' ', text), flags=re.S)
        self.text = text
        n, i = len(text), 0
        self.words, self.redirs, self.heredocs = [], [], []
        self.pipeline = []
        self.start = 0
        cur, has, quoted, bare, glob = [], False, False, False, False
        plain = _PLAIN[self.dialect]

        def end_word():
            nonlocal cur, has, quoted, bare, glob
            if has:
                value = ''.join(cur)
                # PowerShell expands a wildcard in a -Path value also when it is quoted.
                self.words.append(word(value, lit=quoted and not bare, glob=glob or self.dialect == 'ps' and any(ch in value for ch in '*?[')))
            cur, has, quoted, bare, glob = [], False, False, False, False

        while i < n:
            c = text[i]
            m = plain.match(text, i)
            if m:
                piece = m.group(0)
                if self.dialect == 'ps' and not has and piece[0] == '-' and piece.endswith(':'):
                    pass
                if any(ch in piece for ch in '*?['):
                    glob = True
                cur.append(piece)
                has = bare = True
                i = m.end()
                continue
            if c in ' \t':
                end_word()
                i += 1
                continue
            if c in '\r\n':
                end_word()
                self.finish(i, ';')
                i += 1
                if c == '\r' and i < n and text[i] == '\n':
                    i += 1
                if self.heredocs:
                    i = self.read_heredocs(i)
                self.start = i
                continue
            if c == '#':
                if not has and self.dialect != 'cmd':
                    j = text.find('\n', i)
                    i = n if j < 0 else j
                    continue
                cur.append(c)
                has = bare = True
                i += 1
                continue
            if c == "'" and self.dialect != 'cmd':
                j = i + 1
                part = []
                while True:
                    k = text.find("'", j)
                    if k < 0:
                        part.append(text[j:])
                        i = n
                        break
                    part.append(text[j:k])
                    if self.dialect == 'ps' and text.startswith("''", k):
                        part.append("'")
                        j = k + 2
                        continue
                    i = k + 1
                    break
                cur.append(''.join(part))
                has = quoted = True
                continue
            if c == '"':
                value, i = self.read_double(text, i + 1)
                cur.append(value)
                has = quoted = True
                continue
            if c == '\\' and self.dialect == 'bash':
                cur.append(text[i + 1:i + 2])
                has = bare = True
                i += 2
                continue
            if c == '`':
                if self.dialect == 'ps':
                    cur.append(text[i + 1:i + 2])
                    has = bare = True
                    i += 2
                    continue
                end = text.find('`', i + 1)
                end = n if end < 0 else end
                value = self.substitution(text[i + 1:end])
                cur.append(UNKNOWN if value is None else value.rstrip('\n'))
                has = bare = True
                i = end + 1
                continue
            if c == '^' and self.dialect == 'cmd':
                cur.append(text[i + 1:i + 2])
                has = bare = True
                i += 2
                continue
            if c == '%' and self.dialect == 'cmd':
                value, i = self.expand_percent(text, i)
                cur.append(value)
                has = bare = True
                continue
            if c == '$':
                if self.dialect == 'bash' and text.startswith("$'", i):
                    i, value = self.read_ansi(text, i + 2)
                    cur.append(value)
                    has = quoted = True
                    continue
                if self.dialect == 'bash' and text.startswith('$"', i):
                    i += 1
                    continue
                if self.dialect == 'ps' and not has and not self.words:
                    j = self.ps_assignment(text, i)
                    if j is not None:
                        i = j
                        continue
                value, i = self.expand_dollar(text, i)
                was = has
                has = bare = True
                if self.dialect == 'bash' and not was and value and UNKNOWN not in value and re.search(r'\s', value) \
                        and not re.match(r'[A-Za-z]:[\\/]|/', value):
                    # An unquoted expansion splits into words: `X="rm -rf"; $X apps`.
                    parts = value.split()
                    self.words.extend(word(p) for p in parts[:-1])
                    value = parts[-1] if parts else ''
                cur.append(value)
                continue
            if c in ';&|':
                end_word()
                two = text[i:i + 2]
                if c == '&' and self.dialect in {'bash', 'ps'} and text[i:i + 2] == '&>' and self.dialect == 'bash':
                    i += 2
                    if text[i:i + 1] == '>':
                        i += 1
                    self.redirs.append(['>', None])
                    i = self.redirect_target(text, i)
                    continue
                if c == '&' and self.dialect == 'ps' and not self.words and two != '&&':
                    i += 1       # the PowerShell call operator
                    continue
                op = two if two in {'&&', '||', ';;', '|&'} else c
                self.finish(i, '|' if op in {'|', '|&'} else ';')
                i += len(op)
                self.start = i
                continue
            if c in '<>':
                i = self.redirection(text, i, ''.join(cur) if has and bare and not quoted else None)
                if self.dropped_fd:
                    cur, has, quoted, bare = [], False, False, False
                else:
                    end_word()
                    if self.pending_word is not None:
                        self.words.append(self.pending_word)
                continue
            if c == '(':
                i = self.group(text, i, cur, has)
                if self.group_value is not None:
                    cur.append(self.group_value)
                    has = bare = True
                continue
            if c in '{}':
                if self.dialect == 'ps':
                    end_word()
                    if c == '{':
                        end = _match_paren(text, i + 1, 'ps', '{', '}')
                        self.script_block(text[i + 1:end - 1])
                        i = end
                    else:
                        i += 1
                    continue
                if not has and (i + 1 >= n or text[i + 1] in ' \t\r\n;'):
                    i += 1       # a brace group, or its end
                    continue
                if c == '{' and not has or c == '{':
                    end = text.find('}', i)
                    body = text[i + 1:end] if end > 0 else ''
                    if ',' in body and not re.search(r'[\s\'"$`]', body):
                        i = self.brace(text, i, end, cur)
                        cur, has, bare = [], False, False
                        continue
                cur.append(c)
                has = bare = True
                i += 1
                continue
            if c == ')':
                end_word()
                i += 1
                continue
            if c == '@' and self.dialect == 'ps':
                m = re.compile(r'@([\'"])[ \t]*\r?\n(.*?)\r?\n\1@', re.S).match(text, i)
                if m:
                    body = m.group(2)
                    if m.group(1) == '"':
                        body = self.read_double(body.replace('"', '`"'), 0)[0]
                    cur.append(body)
                    has = quoted = True
                    i = m.end()
                    continue
                if text.startswith(('@(', '@{'), i):
                    i += 1
                    continue
                cur.append(c)
                has = bare = True
                i += 1
                continue
            if c == ',' and self.dialect == 'ps':
                end_word()       # a PowerShell list: each item is its own argument
                if self.words:
                    self.words[-1].more = True
                i += 1
                continue
            if c in '\x0b\x0c\xa0' or c.isspace():
                end_word()
                i += 1
                continue
            cur.append(c)
            has = bare = True
            i += 1
        end_word()
        self.finish(n, ';')

    def read_ansi(self, text, i):
        out, n = [], len(text)
        while i < n and text[i] != "'":
            if text[i] == '\\' and i + 1 < n:
                m = re.compile(r'\\(?:x([0-9a-fA-F]{1,2})|u([0-9a-fA-F]{1,4})|([0-7]{1,3}))').match(text, i)
                if m:
                    out.append(chr(int(m.group(1) or m.group(2) or m.group(3), 8 if m.group(3) else 16)))
                    i = m.end()
                    continue
                out.append(_ANSI.get(text[i + 1], text[i + 1]))
                i += 2
                continue
            out.append(text[i])
            i += 1
        return i + 1, ''.join(out)

    def brace(self, text, i, end, cur):
        """`{a,b}c` makes two words."""
        m = _PLAIN['bash'].match(text, end + 1)
        tail = m.group(0) if m else ''
        for item in text[i + 1:end].split(','):
            self.words.append(word(''.join(cur) + item + tail))
        return m.end() if m else end + 1

    def ps_assignment(self, text, i):
        """`$x = 'text'` records the variable; the right side is still read as a command."""
        m = re.compile(r'\$(?:script:|global:|local:|private:)?(env:)?([A-Za-z_]\w*)[ \t]*(\+?=)(?!=)[ \t]*', re.I).match(text, i)
        if not m:
            return None
        name, at = m.group(2), m.end()
        # Read the right side with a private reader so its value is known when it is one word.
        stop = at
        depth_reader = Reader(self.dialect, self.base, self.vars, self.files, self.depth + 1, [])
        stop = _statement_end(text, at)
        rhs = text[at:stop]
        value = None
        if rhs.strip():
            depth_reader.run(rhs)
            made = [c for c in depth_reader.sink if isinstance(c, Command)]
            if len(made) == 1 and len(made[0].words) == 1 and not made[0].redirs:
                value = str(made[0].words[0])
                if len(depth_reader.sink) == 1 and re.match(r'''\s*['"@$\d]''', rhs):
                    made = []
            elif made and program(made[-1].words[0] if made[-1].words else '') == 'join-path':
                value = known_output(made[-1], self)
            for item in depth_reader.sink:
                if isinstance(item, Command) and item not in made and made == []:
                    continue
                self.sink.append(item)
        if m.group(3) == '+=' and value is not None:
            value = (self.get(('env:' if m.group(1) else '') + name) or '') + value
        self.put(name, UNKNOWN if value is None else value, env=bool(m.group(1)))
        item = r"""(?:'[^']*'|"[^"$`]*"|[\w./\\:-]+)"""
        listed = re.fullmatch(rf'\s*@\(\s*({item}(?:[ \t\r]*[,\n]\s*{item})*)?\s*\)\s*', rhs)
        if listed:              # git @x hands on the items
            self.vars['@' + name.casefold()] = '\x1f'.join(a or b or c for a, b, c in re.findall(
                r"""'([^']*)'|"([^"]*)"|([\w./\\:-]+)""", listed.group(1) or ''))
        else:
            self.vars.pop('@' + name.casefold(), None)
        if m.group(1):
            self.sink.append(Command([word('set-env'), word(name), word(value or '')], [], self.base, self.dialect))
        return stop

    def group(self, text, i, cur, has):
        """`( ... )`: a subshell, an argument list or a PowerShell expression."""
        self.group_value = None
        end = _match_paren(text, i + 1, self.dialect)
        inner = text[i + 1:end - 1]
        if self.dialect == 'cmd':
            Reader('cmd', self.base, self.vars, self.files, self.depth + 1, self.sink).run(inner)
            return end
        if self.dialect == 'bash':
            if has or (self.words and not self.words[-1].lit and str(self.words[-1]) not in KEYWORDS
                       and str(self.words[-1]) not in WRAPPERS):
                if has and re.fullmatch(r'[\w:.-]+', ''.join(cur)) and not inner.strip():
                    self.words.append(word(''))      # `name()`: a function definition
                    self.words.clear()
                    cur.clear()
                    return end
                if ''.join(cur).endswith('='):       # an array: X=(a b)
                    reader = Reader('bash', self.base, self.vars, self.files, self.depth + 1, [])
                    reader.run(inner)
                    parts = [w for c in reader.sink if isinstance(c, Command) for w in c.words]
                    self.group_value = ' '.join(parts)
                    return end
            reader = Reader('bash', self.base, dict(self.vars), self.files, self.depth + 1, self.sink)
            first = len(self.sink)
            reader.run(inner)
            self.pipeline_tail = self.sink[first:]
            return end
        # PowerShell
        reader = Reader('ps', self.base, self.vars, self.files, self.depth + 1, self.sink)
        first = len(self.sink)
        joined = _ps_expression(inner, self)
        if joined is not None:
            self.group_value = joined
            return end
        reader.run(inner)
        made = [c for c in self.sink[first:] if isinstance(c, Command)]
        if made:
            value = known_output(made[-1], self)
            self.group_value = UNKNOWN if value is None else value
            tail = re.compile(r'\.(Delete|MoveTo|CopyTo|SetAccessControl|OpenWrite|CreateText|AppendText)\s*\(', re.I).match(text, end)
            if tail:
                name = {'delete': 'remove-item', 'moveto': 'move-item', 'copyto': 'copy-item'}.get(tail.group(1).lower(), 'set-content')
                extra = [word('-Recurse')] if name == 'remove-item' and '$true' in text[tail.end():tail.end() + 12].lower() else []
                target = [w for w in made[-1].words[1:] if not w.startswith('-')]
                self.sink.append(Command([word(name), *extra, *target], [], self.base, 'ps'))
        else:
            self.group_value = UNKNOWN
        return end

    def script_block(self, inner):
        """A `{ ... }` block runs here or in the cmdlet it is handed to."""
        saved = dict(self.vars)
        producers = [c for c in self.pipeline if isinstance(c, Command)]
        targets = _listed_paths(producers)
        if targets:
            self.vars['_'] = targets[0]
        first = len(self.sink)
        Reader('ps', self.base, self.vars, self.files, self.depth + 1, self.sink).run(inner)
        for item in self.sink[first:]:
            if isinstance(item, Command) and len(targets) > 1:
                for i, w in enumerate(item.words):
                    if w == targets[0]:
                        item.words[i:i + 1] = targets
                        break
        self.vars.pop('_', None)
        if '_' in saved:
            self.vars['_'] = saved['_']

    # -- redirections --

    def redirection(self, text, i, fd):
        """At `<` or `>`. Sets dropped_fd when the word so far was a descriptor."""
        self.dropped_fd = bool(fd is not None and re.fullmatch(r'\d+|\*', fd))
        self.pending_word = None
        n = len(text)
        if text[i] == '<':
            if text.startswith('<<<', i):
                self.redirs.append(['<<<', None])
                return self.redirect_target(text, i + 3)
            if text.startswith('<<', i) and self.dialect == 'bash':
                m = re.compile(r'<<(-?)[ \t]*(?:\'([^\'\n]*)\'|"([^"\n]*)"|\\?([^\s;&|<>()\'"]+))').match(text, i)
                if m:
                    quoted = m.group(2) is not None or m.group(3) is not None or '\\' in m.group(0)
                    tag = next(g for g in m.groups()[1:] if g is not None)
                    entry = ['<<', None]
                    self.redirs.append(entry)
                    self.heredocs.append((tag, bool(m.group(1)), quoted, entry))
                    return m.end()
                return i + 2
            if text.startswith('<(', i) and self.dialect == 'bash':
                end = _match_paren(text, i + 2, 'bash')
                self.substitution(text[i + 2:end - 1])
                self.pending_word = word('/dev/fd/63')
                return end
            j = i + (2 if text[i:i + 2] in {'<&', '<>'} else 1)
            self.redirs.append(['>' if text[i:i + 2] == '<>' else '<', None])      # `<>` opens the file for writing too
            return self.redirect_target(text, j)
        if text.startswith('>(', i) and self.dialect == 'bash':
            end = _match_paren(text, i + 2, 'bash')
            first = len(self.sink)
            self.substitution(text[i + 2:end - 1])
            for item in self.sink[first:]:
                if isinstance(item, Command):
                    item.piped = True
            self.pending_word = word('/dev/fd/63')
            return end
        j = i + 1
        op = '>'
        if text[j:j + 1] == '>':
            op, j = '>>', j + 1
        elif text[j:j + 1] == '|':
            j += 1
        elif text[j:j + 1] == '&':
            m = re.compile(r'&(?:\d+|-)').match(text, j)
            if m:
                return m.end()
            j += 1
        while j < n and text[j] in ' \t':
            j += 1
        if text.startswith('>(', j):
            return j
        self.redirs.append([op, None])
        return self.redirect_target(text, j)

    def redirect_target(self, text, i):
        """Read one word as the target of the last redirection."""
        n = len(text)
        while i < n and text[i] in ' \t':
            i += 1
        entry = self.redirs[-1]
        cur, dyn = [], False
        while i < n and text[i] not in ' \t\r\n;&|<>)':
            c = text[i]
            if c == "'" and self.dialect != 'cmd':
                j = text.find("'", i + 1)
                j = n if j < 0 else j
                cur.append(text[i + 1:j])
                i = j + 1
            elif c == '"':
                value, i = self.read_double(text, i + 1)
                cur.append(value)
            elif c == '$' and self.dialect != 'cmd':
                value, i = self.expand_dollar(text, i)
                cur.append(value)
            elif c == '%' and self.dialect == 'cmd':
                value, i = self.expand_percent(text, i)
                cur.append(value)
            elif (c == '\\' and self.dialect == 'bash') or (c == '`' and self.dialect == 'ps') or (c == '^' and self.dialect == 'cmd'):
                cur.append(text[i + 1:i + 2])
                i += 2
            elif c == '(':
                i = _match_paren(text, i + 1, self.dialect)
                cur.append(UNKNOWN)
            else:
                cur.append(c)
                i += 1
        entry[1] = word(''.join(cur), dyn)
        return i

    def read_heredocs(self, i):
        text = self.text
        for tag, strip, quoted, entry in self.heredocs:
            lines, n = [], len(text)
            while i < n:
                j = text.find('\n', i)
                j = n if j < 0 else j
                line = text[i:j].rstrip('\r')
                i = min(j + 1, n)
                if (line.lstrip('\t') if strip else line) == tag:
                    break
                lines.append(line.lstrip('\t') if strip else line)
                if j >= n:
                    break
            body = '\n'.join(lines) + ('\n' if lines else '')
            if not quoted and ('$' in body or '`' in body):
                body = self.read_double(body.replace('"', '\\"'), 0)[0]
            entry[1] = word(body, lit=True)
        self.heredocs = []
        self.settle_stdin()
        return i

    # -- commands --

    def finish(self, end, op):
        words, redirs = self.words, self.redirs
        self.words, self.redirs = [], []
        tail = getattr(self, 'pipeline_tail', None)
        self.pipeline_tail = None
        if tail and not words:
            for item in tail:          # `( a; b ) > file` and `( a ) | b`
                if isinstance(item, Command) and redirs:
                    item.redirs.extend(redirs)
            self.pipeline.extend(tail)
            if op != '|':
                self.pipeline = []
            return
        if words or redirs:
            cmd = Command(words, redirs, self.base, self.dialect, env={}, text=self.text[self.start:end].strip(),
                          piped=bool(self.pipeline), producers=self.pipeline)
            # What is piped on from a here-document waits for it too.
            waiting = any(r[0] == '<<' and r[1] is None for r in redirs) or any(p in getattr(self, 'waiting', []) for p in self.pipeline)
            made = [cmd] if waiting else self.resolve(cmd)
            self.sink.extend(made) if waiting else None
            self.waiting = getattr(self, 'waiting', [])
            if waiting:
                self.waiting.append(cmd)
            self.pipeline = self.pipeline + (made if made else [cmd])
        if op != '|':
            self.pipeline = []

    def settle_stdin(self):
        """Commands whose here-document has now been read can be resolved."""
        for cmd in getattr(self, 'waiting', []):
            if cmd in self.sink:
                self.sink.remove(cmd)
            self.resolve(cmd)
        self.waiting = []

    def resolve(self, cmd):
        """Strip assignments and wrappers, follow interpreters, record the result."""
        words, env = list(cmd.words), {}
        guard = 0
        if self.dialect == 'ps' and any(re.fullmatch(r'@[A-Za-z_]\w*', w) and not w.lit for w in words[1:]):    # git @options
            unknown = [UNKNOWN] if program(words[0]) == 'git' else None
            words = [x for w in words for listed in [self.vars.get(w.casefold()) if re.fullmatch(r'@[A-Za-z_]\w*', w) and not w.lit else None]
                     for x in ([word(v) for v in listed.split('\x1f')] if listed is not None else
                               [word(v) for v in unknown] if unknown and re.fullmatch(r'@[A-Za-z_]\w*', w) and not w.lit and w not in {'@u', '@upstream'} else [w])]
        while words:
            guard += 1
            if guard > 60:
                break
            head = words[0]
            m = ASSIGN.match(head) if self.dialect == 'bash' and not head.lit else None
            if m:
                value = ((self.get(m.group(1)) or '') if m.group(2) else '') + m.group(3)
                env[m.group(1)] = value
                words = words[1:]
                continue
            name = program(head)
            if not head.lit and str(head) in KEYWORDS:
                words = words[1:]
                continue
            if name in {'export', 'declare', 'local', 'typeset', 'readonly'} and self.dialect == 'bash':
                for w in words[1:]:
                    a = ASSIGN.match(w)
                    if a:
                        self.put(a.group(1), a.group(3))
                        env[a.group(1)] = a.group(3)
                break
            if name == 'set' and self.dialect == 'cmd':
                a = ASSIGN.match(' '.join(words[1:]).strip().removeprefix('/a').removeprefix('/A').strip())
                if a:
                    self.put(a.group(1), a.group(3))
                    env[a.group(1)] = a.group(3)
                break
            if name == 'for' and self.dialect == 'bash' and len(words) >= 3 and str(words[2]) == 'in':
                items = [str(w) for w in words[3:]]
                # The body is read once; a command that uses the variable is
                # then judged once per value (each_value).
                name = str(words[1])
                if len(items) > 40:
                    items = items[:40] + [UNKNOWN]
                mark = LOOP + name + LOOP
                if any(mark in x for x in items):       # `for i in $i`: the values of the outer loop
                    outer = [str(x) for x in self.vars.get(mark) or [UNKNOWN]]
                    items = [x.replace(mark, v) for x in items for v in (outer if mark in x else [''])][:40]
                self.put(name, mark if items else UNKNOWN)
                self.vars[mark] = items
                return []
            if name == 'for' and self.dialect == 'cmd':
                at = next((k for k, w in enumerate(words) if w.casefold() == 'do'), None)
                if at is None:
                    break
                words = words[at + 1:]
                continue
            if name in WRAPPERS and (not head.lit or name not in KEYWORDS):
                rest = words[1:]
                if name in RUNNERS:
                    while rest and rest[0].startswith('-'):         # uv --project x run ...
                        rest = rest[2:] if str(rest[0]) in RUNNER_VALUES else rest[1:]
                    if rest and rest[0] == 'run':
                        rest = rest[1:]
                        while rest and rest[0].startswith('-'):
                            if rest[0] == '-m':
                                rest = [word('python'), *rest]
                                break
                            rest = rest[2:] if str(rest[0]) in RUNNER_VALUES else rest[1:]
                        words = rest
                        continue
                    break
                takes = WRAPPERS[name]
                while rest and rest[0].startswith('-') and rest[0] != '-':
                    opt = str(rest[0])
                    if name == 'env' and opt in {'-S', '--split-string'} and len(rest) > 1:
                        rest = [word(w) for w in rest[1].split()] + rest[2:]
                        break
                    if name == 'command' and opt in {'-v', '-V'}:
                        return self.record(cmd, words, env)
                    if name == 'env' and opt in {'-C', '--chdir'} and len(rest) > 1:
                        cmd.base = join_path(cmd.base, rest[1], self.dialect)
                    rest = rest[2:] if opt in takes else rest[1:]
                if name in {'timeout', 'gtimeout'} and rest:
                    rest = rest[1:]
                if name == 'env':
                    while rest and ASSIGN.match(rest[0]):
                        a = ASSIGN.match(rest[0])
                        env[a.group(1)] = a.group(3)
                        rest = rest[1:]
                words = rest
                continue
            break
        if env and not words:
            for key, value in env.items():
                self.put(key, value)
            if cmd.redirs or env:
                return self.record(cmd, [word('set-env')] + [word(x) for kv in env.items() for x in kv], env)
        if not words:
            return self.record(cmd, [], env) if cmd.redirs else []
        return self.each_value(cmd, words, env)

    def each_value(self, cmd, words, env):
        """dispatch(), once per value when a loop variable is used in the command."""
        parts = [*words, *[t for _op, t in cmd.redirs if t], *env.values(), cmd.stdin or '',
                 *[w for p in cmd.producers if isinstance(p, Command) for w in p.words]]
        mark = next((m.group(0) for p in parts for m in [LOOP_MARK.search(p)] if m), None)
        if mark is None:
            return self.dispatch(cmd, words, env)
        values = self.vars.get(mark) or [UNKNOWN]
        if program(words[0]) in SHOWS and not any(op in {'>', '>>'} for op, _t in cmd.redirs):
            values = values[:3]         # what a reader reads is only advised on
        if program(words[0]) in {'cd', 'pushd', 'set-location'}:
            values = values[:1]
        made = []
        for value in values:
            if len(self.sink) > MAX_COMMANDS:
                self.sink.append(Command([word(UNKNOWN)], [], self.base, self.dialect, text='nesting too deep'))
                break

            def put(w, v=value):
                if mark not in w:
                    return w
                return word(w.replace(mark, v), glob=getattr(w, 'glob', False) or any(c in v for c in '*?['))
            producers = [Command([put(w) for w in p.words], p.redirs, p.base, p.dialect, p.env, p.text, p.stdin, p.piped, p.producers)
                         if isinstance(p, Command) else p for p in cmd.producers]
            copy = Command([put(w) for w in words], [(op, put(t) if t else t) for op, t in cmd.redirs], cmd.base, cmd.dialect,
                           cmd.env, cmd.text, cmd.stdin.replace(mark, value) if cmd.stdin else cmd.stdin, cmd.piped, producers)
            made += self.each_value(copy, copy.words, {k: v.replace(mark, value) for k, v in env.items()}) or []
        return made

    def record(self, cmd, words, env):
        made = Command(words, cmd.redirs, cmd.base, cmd.dialect, env, cmd.text, stdin_text(cmd, self), cmd.piped, cmd.producers)
        if self.dialect == 'ps' and '::' in cmd.text:
            made.vars = dict(self.vars)
        self.sink.append(made)
        self.note_written(made)
        return [made]

    def note_written(self, cmd):
        """Remember a script this same command writes, in case it then runs it."""
        for op, target in cmd.redirs:
            if op in {'>', '>>'} and target and cmd.prog in {'cat', 'echo', 'printf', 'write-output'}:
                body = known_output(cmd, self)
                self.files[_file_key(target, cmd.base, self.dialect)] = body
        if cmd.prog == 'tee' and cmd.stdin is not None:
            for w in cmd.words[1:]:
                if not w.startswith('-'):
                    self.files[_file_key(w, cmd.base, self.dialect)] = cmd.stdin
        if cmd.prog in {'set-content', 'add-content', 'out-file', 'new-item'}:
            path, value = ps_value(cmd, '-path', '-literalpath', '-filepath'), ps_value(cmd, '-value')
            rest = ps_positional(cmd)
            path = path or (rest.pop(0) if rest else None)
            value = value if value is not None else (rest[0] if rest else cmd.stdin)
            if path is not None and value is not None:
                self.files[_file_key(path, cmd.base, self.dialect)] = str(value)
        if cmd.prog in {'cp', 'mv', 'copy-item', 'move-item'}:
            rest = [w for w in cmd.words[1:] if not w.startswith('-')]
            if len(rest) == 2:
                body = self.files.get(_file_key(rest[0], cmd.base, self.dialect))
                if body is not None:
                    self.files[_file_key(rest[1], cmd.base, self.dialect)] = body

    def nested(self, dialect, text, base, env):
        inner = dict(self.vars)
        for key, value in env.items():
            inner[key] = inner['env:' + key.casefold()] = inner['ENV:' + key.casefold()] = value
        Reader(dialect, base, inner, self.files, self.depth + 1, self.sink).run(text)

    def script(self, target, base):
        """Text of a script this same command wrote, else None.

        Text that cannot be worked out (a file edited or generated by another
        program) is the same as a script already on disk: not read here."""
        body = self.files.get(_file_key(target, base, self.dialect))
        return None if body == UNKNOWN else body

    def dispatch(self, cmd, words, env):
        name = program(words[0])
        args = words[1:]
        base = cmd.base
        first = len(self.sink)
        made = self.record(cmd, words, env)
        fed = made[0].stdin
        if name in {'popd', 'pop-location'} and self.folders:
            self.base = self.folders.pop()
        elif name in {'cd', 'set-location', 'sl', 'chdir', 'pushd', 'push-location'}:
            if name in {'pushd', 'push-location'}:
                self.folders.append(self.base)
            target = next((w for w in args if not w.startswith('-') and w.casefold() != '/d'), None)
            before = self.base
            if target is None and '-' in map(str, args):        # `cd -`: back to the folder before
                self.base = self.previous if self.previous is not None else self.base
            elif name != 'cd' or target is not None or self.dialect != 'cmd':
                self.base = join_path(self.base, target if target is not None else '~', self.dialect)
            self.previous = before
        elif name in SHELLS:
            text, rest = option_text(args, {'-c'}, cluster='c')
            if any(str(w) == '-n' for w in args[:next((k for k, w in enumerate(args) if not w.startswith('-') or 'c' in str(w)), len(args))]):
                pass                    # bash -n reads the text and runs nothing
            elif text is not None:
                self.positional(rest)
                self.nested('bash', text, base, env)
            else:
                file = next((w for w in args if not w.startswith(('-', '+'))), None)
                body = self.script(file, base) if file is not None else fed
                if body is not None:
                    self.nested('bash', body, base, env)
                elif file is None and cmd.piped:
                    self.sink.append(Command([word(UNKNOWN)], [], base, 'bash', text='text of unknown origin piped into a shell'))
        elif name in {'source', '.'} and args:
            body = self.script(args[0], base)
            if body is not None:
                Reader(self.dialect, base, self.vars, self.files, self.depth + 1, self.sink).run(body)
            elif args[0].startswith('/dev/fd'):
                pass
        elif name == 'eval':
            Reader('bash', base, self.vars, self.files, self.depth + 1, self.sink).run(' '.join(args))
        elif name in {'iex', 'invoke-expression'}:
            text = ' '.join(w for w in args if w.casefold() != '-command') or fed
            if text:
                Reader('ps', base, self.vars, self.files, self.depth + 1, self.sink).run(text)
        elif name in POWERSHELLS:
            self.powershell(args, fed, base, env)
        elif name == 'cmd':
            at = next((k for k, w in enumerate(args) if re.fullmatch(r'/[a-z]*[ckr]', w, re.I) or re.match(r'/[ckr]\S', w, re.I)), None)
            if at is not None:
                head = args[at][2:] if len(args[at]) > 2 and args[at][1].lower() in 'ckr' else ''
                self.nested('cmd', ' '.join(filter(None, [head, *_cmd_quote(args[at + 1:])])), base, env)
        elif name == 'wsl':
            at = next((k for k, w in enumerate(args) if w in {'-e', '--exec', '--'}), None)
            rest = args[at + 1:] if at is not None else [w for w in args if not w.startswith('-')]
            if rest:
                self.nested('bash', ' '.join(rest), base, env)
        elif name in {'start-process', 'saps', 'start'}:
            self.start_process(made[0], base, env)
        elif name in {'invoke-command', 'icm', 'foreach-object', '%', 'foreach', 'where-object', '?'}:
            pass            # their script blocks were read in place
        elif name == 'xargs' or name == 'parallel':
            self.xargs(cmd, args, base, env, fed)
        elif name == 'find':
            self.find(args, base, env)
        elif name == 'trap' and args:
            self.nested('bash', str(args[0]), base, env)
        elif name == 'ssh':
            pass
        elif PYTHONS.match(name):
            self.python(args, fed, cmd, base, env)
        elif name in NODES:
            text, rest = option_text(args, {'-e', '--eval', '-p', '--print', 'eval'}, cluster='ep', joined=r'(?:--eval=|--print=|-[ep])(.+)')
            file = next((w for w in args if not w.startswith('-')), None)
            if text is None and file is not None:
                text = self.script(file, base)
            elif text is None and (fed is not None):
                text = fed
            if text is not None:
                self.sink.append(Code('js', text, base, env, rest))
        elif name in OTHER_CODE:
            text, rest = option_text(args, set(OTHER_CODE[name]), cluster='eE' if name != 'php' else 'r',
                                     joined=r'-[acdfFlnpsuvwW]*[eE](.+)' if name != 'php' else r'-r(.+)')
            if text is None:
                file = next((w for w in args if not w.startswith('-')), None)
                text = self.script(file, base) if file is not None else fed
            if text is not None:
                self.sink.append(Code(name, text, base, env, rest))
        elif self.script(words[0], base) is not None:      # ./x.sh written a moment ago
            low = str(words[0]).lower()
            self.nested('ps' if low.endswith('.ps1') else 'cmd' if low.endswith(('.bat', '.cmd')) else 'bash',
                        self.script(words[0], base), base, env)
        return [c for c in self.sink[first:] if isinstance(c, Command)] or made

    def positional(self, rest):
        for index, value in enumerate(rest):
            self.vars[str(index)] = str(value)

    def python(self, args, fed, cmd, base, env):
        rest, i = list(args), 0
        while i < len(rest):
            w = str(rest[i])
            if w == '-c' or re.fullmatch(r'-[A-Za-z]*c', w):
                if i + 1 < len(rest):
                    self.sink.append(Code('python', str(rest[i + 1]), base, env, rest[i + 2:]))
                return
            joined = re.fullmatch(r'-[bBdEhiIOPqRsSuvVx]*c(.+)', w, re.S)      # python -c"text"
            if joined:
                self.sink.append(Code('python', joined.group(1), base, env, rest[i + 1:]))
                return
            if w == '-m' or re.fullmatch(r'-[bBdEhiIOPqRsSuvVx]*m.*', w):
                named = w.split('m', 1)[1]
                inner = [word(named), *rest[i + 1:]] if named else rest[i + 1:]
                if inner:
                    module = Command([word(str(inner[0]).split('.')[0] if inner[0] != 'alembic.config' else 'alembic'), *inner[1:]],
                                     [], base, cmd.dialect, env, cmd.text)
                    self.sink.append(module)
                return
            if w in {'-X', '-W'}:
                i += 2
                continue
            if w.startswith('-') and w != '-':
                i += 1
                continue
            break
        tail = rest[i:]
        if not tail or tail[0] == '-':
            if fed is not None:
                self.sink.append(Code('python', fed, base, env, tail[1:]))
            elif cmd.piped:
                self.sink.append(Code('python', UNKNOWN, base, env, tail[1:]))
            return
        body = self.script(tail[0], base)
        if body is not None:
            self.sink.append(Code('python', body, base, env, tail[1:]))

    def powershell(self, args, fed, base, env):
        i, rest = 0, list(args)
        while i < len(rest):
            low = rest[i].casefold()
            if low.startswith('-') and '-encodedcommand'.startswith(low) and low not in {'-', '-ex'} and low.startswith('-e'):
                if i + 1 < len(rest):
                    try:
                        text = base64.b64decode(str(rest[i + 1]) + '==').decode('utf-16-le')
                    except (binascii.Error, ValueError, UnicodeDecodeError):
                        text = None
                    if text is None:
                        self.sink.append(Command([word(UNKNOWN)], [], base, 'ps', text='unreadable encoded command'))
                    else:
                        self.nested('ps', text, base, env)
                return
            if low in {'-command', '-c', '/c', '/command'} or (len(low) > 3 and '-command'.startswith(low)):
                tail = rest[i + 1:]
                if tail == ['-'] or not tail:
                    if fed:
                        self.nested('ps', fed, base, env)
                    return
                self.nested('ps', ' '.join(tail), base, env)
                return
            if low in {'-file', '-f'} or (len(low) > 2 and '-file'.startswith(low)):
                body = self.script(rest[i + 1], base) if i + 1 < len(rest) else None
                if body is not None:
                    self.nested('ps', body, base, env)
                return
            if low.startswith('-'):
                i += 2 if low in {'-executionpolicy', '-ep', '-ex', '-exec', '-version', '-outputformat', '-inputformat',
                                  '-windowstyle', '-w', '-configurationname', '-workingdirectory', '-wd'} else 1
                continue
            self.nested('ps', ' '.join(rest[i:]), base, env)
            return
        if fed:
            self.nested('ps', fed, base, env)

    def start_process(self, cmd, base, env):
        file = ps_value(cmd, '-filepath')
        listed = ps_value(cmd, '-argumentlist', '-args', every=True)
        where = ps_value(cmd, '-workingdirectory')
        rest = ps_positional(cmd, values=START_PROCESS_VALUES, lists={'-argumentlist', '-args'})
        for name in ('-redirectstandardoutput', '-redirectstandarderror'):
            target = ps_value(cmd, name)
            if target is not None:
                self.sink.append(Command([word('touch'), target], [], base, self.dialect, env))
        if program(cmd.words[0]) == 'start' and self.dialect == 'cmd':
            rest = [w for w in cmd.words[1:] if not re.fullmatch(r'/[a-z]+', w, re.I)]
        if file is None and rest:
            file, rest = rest[0], rest[1:]
        if file is None:
            return
        args = list(listed or []) + rest
        text = ' '.join([_quote(file), *(str(a) if re.search(r'\s', a) and len(args) == 1 else _quote(a) for a in args)])
        self.nested(self.dialect, text, join_path(base, where, self.dialect) if where else base, env)

    def xargs(self, cmd, args, base, env, fed):
        i = 0
        replace = None
        while i < len(args) and args[i].startswith('-'):
            w = str(args[i])
            if w in {'-I', '-i', '--replace'}:
                replace = str(args[i + 1]) if w == '-I' and i + 1 < len(args) else '{}'
                i += 2 if w == '-I' else 1
            elif w.startswith('-I'):
                replace, i = w[2:], i + 1
            elif w in {'-n', '-P', '-L', '-d', '-a', '-s', '-E', '-j', '--max-args', '--max-procs', '--delimiter', '--arg-file'}:
                i += 2
            else:
                i += 1
        inner = list(args[i:]) or [word('echo')]
        items = [word(x) for x in fed.replace('\0', ' ').split()] if fed is not None else _listed_paths(cmd.producers)
        items = items or [word(UNKNOWN)]
        if replace:
            words = []
            for w in inner:
                if w == replace:
                    words.extend(items)
                elif replace in w:
                    words.append(word(w.replace(replace, str(items[0])), glob=w.glob))
                else:
                    words.append(w)
        else:
            words = inner + items
        sub = Command(words, [], base, cmd.dialect, env, cmd.text)
        reader = Reader(self.dialect, base, self.vars, self.files, self.depth + 1, self.sink)
        reader.text, reader.start = cmd.text, 0
        reader.resolve(sub)

    def find(self, args, base, env):
        roots = []
        for w in args:
            if w.startswith(('-', '(', '!')):
                break
            roots.append(w)
        roots = roots or [word('.')]
        tests = [str(w).casefold() for w in args]
        narrowed = [word(str(args[k + 1])) for k, w in enumerate(tests[:-1]) if w in {'-name', '-iname', '-path', '-wholename'}]
        for i, w in enumerate(args):
            if w == '-delete' and any(tests[k:k + 2] == ['-type', 'd'] for k in range(i)) and not {'-o', '-or', '!', '-not', ','} & set(tests):
                continue            # find removes a folder only when it is empty
            if w == '-delete':
                whole = [r if not narrowed else word(str(r).rstrip('/\\') + '/**/' + narrowed[0], glob=True) for r in roots]
                self.sink.append(Command([word('rm'), *([] if narrowed else [word('-r')]), *whole], [], base, self.dialect, env))
            elif w in {'-exec', '-execdir', '-ok', '-okdir'}:
                end = next((k for k in range(i + 1, len(args)) if args[k] in {';', '+'} or args[k] == '\\;'), len(args))
                inner = []
                for x in args[i + 1:end]:
                    if x == '{}':
                        inner.extend(word(str(r).rstrip('/\\') + ('/**/' + narrowed[0] if narrowed else ''), glob=bool(narrowed)) for r in roots)
                    else:
                        inner.append(word(str(x).replace('{}', str(roots[0])), glob=x.glob))
                if inner:
                    if not narrowed and program(inner[0]) in {'rm', 'unlink', 'shred'}:
                        inner.insert(1, word('-r'))     # every file below the start folder
                    reader = Reader(self.dialect, base, self.vars, self.files, self.depth + 1, self.sink)
                    reader.text, reader.start = ' '.join(inner), 0
                    reader.resolve(Command(inner, [], base, self.dialect, env))
            elif w in {'-fprint', '-fprint0', '-fprintf', '-fls'} and i + 1 < len(args):
                self.sink.append(Command([word('touch'), args[i + 1]], [], base, self.dialect, env))


# --- helpers ----------------------------------------------------------------

START_PROCESS_VALUES = frozenset({'-filepath', '-workingdirectory', '-verb', '-windowstyle', '-redirectstandardoutput',
                                  '-redirectstandarderror', '-redirectstandardinput', '-credential', '-environment'})


def _statement_end(text, i):
    """End of one PowerShell statement starting at i."""
    n = len(text)
    while i < n:
        c = text[i]
        if c == "'":
            j = text.find("'", i + 1)
            i = n if j < 0 else j + 1
        elif text.startswith(("@'", '@"'), i):
            m = re.compile(r'@([\'"])[ \t]*\r?\n.*?\r?\n\1@', re.S).match(text, i)
            i = m.end() if m else i + 2
        elif c == '"':
            i += 1
            while i < n and text[i] != '"':
                i += 2 if text[i] == '`' else 1
            i += 1
        elif c == '`':
            i += 2
        elif c in '({':
            i = _match_paren(text, i + 1, 'ps', c, ')' if c == '(' else '}')
        elif c in ';\r\n':
            return i
        else:
            i += 1
    return n


def _ps_expression(inner, reader):
    """Value of a simple string expression: 'a'+'b', "a{0}" -f 'x', [char]47."""
    text = inner.strip()
    if not re.match(r'''^(?:['"$]|\[char\])''', text, re.I):
        return None
    parts, i, n = [], 0, len(text)
    while i < n:
        while i < n and text[i] in ' \t+':
            i += 1
        if i >= n:
            break
        if text[i] == "'":
            j = text.find("'", i + 1)
            if j < 0:
                return None
            parts.append(text[i + 1:j])
            i = j + 1
        elif text[i] == '"':
            value, i = reader.read_double(text, i + 1)
            parts.append(value)
        elif text[i] == '$':
            value, i = reader.expand_dollar(text, i)
            parts.append(value)
        else:
            m = re.compile(r'\[char\]\s*(0x[0-9a-f]+|\d+)', re.I).match(text, i)
            if not m:
                return None
            code = int(m.group(1), 16 if m.group(1)[:2].casefold() == '0x' else 10)
            if code > 0xffff:
                return None
            parts.append(chr(code))
            i = m.end()
    return ''.join(parts)


def _quote(w):
    text = str(w)
    return "'" + text.replace("'", "''") + "'" if re.search(r'[\s;&|<>()"$`]', text) or not text else text


def _cmd_quote(words):
    return ['"' + w + '"' if w.lit and re.search(r'\s', w) and len(words) > 1 else str(w) for w in words]


def option_text(args, names, cluster='', joined=None):
    """(value of the first of `names`, the arguments after it), else (None, args)."""
    for i, w in enumerate(args):
        if w in names or (cluster and re.fullmatch(r'-[A-Za-z]*[' + cluster + r']', w)):
            return (str(args[i + 1]) if i + 1 < len(args) else ''), args[i + 2:]
        m = re.fullmatch(joined, w, re.S) if joined else None
        if m:
            return m.group(1), args[i + 1:]
        if not w.startswith(('-', '+')):
            break
    return None, args


def ps_value(cmd, *names, every=False):
    """Value of a PowerShell parameter, with abbreviations; a list when `every`."""
    words = cmd.words
    if '-literalpath' in names:
        names = (*names, '-lp', '-pspath')
    for i, w in enumerate(words[1:], 1):
        low = w.casefold()
        inline = None
        if low.startswith('-') and ':' in low:
            low, inline = low.split(':', 1)[0], w.split(':', 1)[1]
        if low.startswith('-') and len(low) > 1 and any(n == low or (len(low) > 3 and n.startswith(low)) for n in names):
            if inline:
                return [word(inline)] if every else word(inline)
            values = []
            for x in words[i + 1:]:
                if x.startswith('-') and not x.lit and re.match(r'-[A-Za-z]', x) and not every:
                    break
                if every and x.casefold() in START_PROCESS_VALUES | {'-nonewwindow', '-wait', '-passthru'}:
                    break
                values.append(x)
                if not every:
                    break
            return values if every else (values[0] if values else None)
    return None


def ps_list(words, first):
    """The words of the PowerShell list `a, b, c` that starts with this word."""
    at = next((i for i, w in enumerate(words) if w is first), None)
    if at is None:
        return [first]
    out = [first]
    while words[at].more and at + 1 < len(words):
        at += 1
        out.append(words[at])
    return out


PS_VALUE_PARAMS = frozenset('''-path -literalpath -lp -pspath -filepath -destination -value -filter -include -exclude -credential
-stream -encoding -erroraction -ea -warningaction -errorvariable -outvariable -name -itemtype -type -target -delimiter -depth
-totalcount -tail -workingdirectory -verb -windowstyle -redirectstandardoutput -redirectstandarderror -property -inputobject
-outfile -infile -uri -method -headers -body -destinationpath -compressionlevel'''.split())


def ps_positional(cmd, values=PS_VALUE_PARAMS, lists=()):
    out, i, words = [], 1, cmd.words
    while i < len(words):
        low = words[i].casefold()
        if low.startswith('-') and re.match(r'-[a-z]', low) and not words[i].lit:
            if low in lists:
                break
            hit = low in values or (len(low) > 3 and any(v.startswith(low) for v in values))
            i += 2 if hit and ':' not in low else 1
            continue
        out.append(words[i])
        i += 1
    return out


def _listed_paths(producers):
    """Paths a pipeline is known to list (find, ls, Get-ChildItem, echo, git ls-files)."""
    out = []
    for cmd in producers:
        if not isinstance(cmd, Command):
            continue
        if cmd.prog in {'get-childitem', 'gci', 'ls', 'dir', 'get-item', 'gi', 'resolve-path'}:
            named = ps_value(cmd, '-path', '-literalpath') if cmd.dialect == 'ps' else None
            rest = [named] if named is not None else (ps_positional(cmd) if cmd.dialect == 'ps' else
                                                      [w for w in cmd.words[1:] if not w.startswith('-')])
            flt = ps_value(cmd, '-filter', '-include') if cmd.dialect == 'ps' else None
            rest = rest or [word('.')]
            out = [word(str(r).rstrip('/\\') + '/**/' + flt, glob=True) if flt else r for r in rest]
        elif cmd.prog == 'find':
            roots = []
            for w in cmd.words[1:]:
                if w.startswith(('-', '(', '!')):
                    break
                roots.append(w)
            names = [cmd.words[i + 1] for i, w in enumerate(cmd.words[:-1]) if w in {'-name', '-iname'}]
            out = [word(str(r).rstrip('/\\') + '/**/' + names[0], glob=True) if names else r for r in roots or [word('.')]]
        elif cmd.prog in {'echo', 'printf', 'write-output'}:
            text = known_output(cmd, None)
            out = [word(x) for x in (text or '').split()] or out
    return out


def in_quotes(text, at):
    """`at` is inside a PowerShell string, and not in a $( ) that runs there."""
    quote, i = '', 0
    while i < at:
        ch = text[i]
        if ch == '`' and quote != "'":
            i += 2
            continue
        if quote == '"' and text.startswith('$(', i):
            end = _match_paren(text, i + 2, 'ps')
            if end > at:
                return in_quotes(text[i + 2:end - 1], at - i - 2)
            i = end
            continue
        if ch in '\'"' and quote in {'', ch}:
            quote = '' if quote else ch
        i += 1
    return bool(quote)


def known_output(cmd, reader):
    """What a simple command prints, when that is certain; else None."""
    if cmd is None:
        return None
    name, args = cmd.prog, cmd.words[1:]
    if name in {'echo', 'write-output', 'write-host'}:
        flags = ''
        while args and re.fullmatch(r'-[neE]+', args[0]):
            flags, args = flags + args[0], args[1:]
        text = ' '.join(args)
        if 'e' in flags:
            text = _printf_escapes(text)
        return text + ('' if 'n' in flags else '\n')
    if name == 'printf' and args:
        fmt, rest = _printf_escapes(str(args[0])), list(args[1:])
        if '%' not in fmt:
            return fmt
        out = []
        rounds = 0
        while True:
            used = False

            def fill(m):
                nonlocal used
                if m.group(0) == '%%':
                    return '%'
                used = True
                value = str(rest.pop(0)) if rest else ''
                return _printf_escapes(value) if m.group(1) == 'b' else value
            out.append(re.sub(r'%%|%[-0-9.]*([a-zA-Z])', fill, fmt))
            rounds += 1
            if not rest or not used or rounds > 500:
                return ''.join(out)
    if name == 'cat':
        if not [w for w in args if not w.startswith('-')] or list(args) == ['-']:
            return cmd.stdin if cmd.stdin is not None else (stdin_text(cmd, reader) if reader else None)
        if reader is not None and len(args) == 1:
            return reader.files.get(_file_key(args[0], cmd.base, reader.dialect))
        return None
    if name == 'base64' and any(w in {'-d', '-D', '--decode', '-di'} for w in args):
        text = cmd.stdin if cmd.stdin is not None else (stdin_text(cmd, reader) if reader else None)
        return decode64(text)
    if name == 'mktemp':
        return SCRATCH + ('/' + str(args[-1]) if args and not args[-1].startswith('-') else '/x')
    if name in {'cygpath', 'realpath', 'readlink'} and args:
        return str(args[-1])
    if name == 'dirname' and args:
        return re.split(r'[\\/](?=[^\\/]*$)', str(args[-1]))[0] if re.search(r'[\\/]', args[-1]) else '.'
    if name == 'pwd' or name == 'get-location':
        return str(cmd.base) if cmd.base is not None else None
    if name == 'join-path' and len(args) >= 2:
        rest = [w for w in args if w.casefold() not in {'-path', '-childpath'}]
        return '/'.join(str(w) for w in rest)
    if name in {'rev', 'tr', 'sed', 'xxd'}:
        return _filtered(cmd, reader)
    if name == 'git' and 'rev-parse' in args and '--show-toplevel' in args:
        return str(cmd.base) if cmd.base is not None and (Path(cmd.base) / '.git').exists() else None
    if name == 'get-content' or name == 'gc':
        rest = ps_positional(cmd)
        return reader.files.get(_file_key(rest[0], cmd.base, reader.dialect)) if reader and rest else None
    return None


def _filtered(cmd, reader):
    text = cmd.stdin if cmd.stdin is not None else (stdin_text(cmd, reader) if reader else None)
    if text is None:
        return None
    args = [str(w) for w in cmd.words[1:]]
    if cmd.prog == 'rev':
        return '\n'.join(line[::-1] for line in text.split('\n'))
    if cmd.prog == 'tr' and len(args) == 2 and args[0] == '-d':
        return ''.join(c for c in text if c not in args[1])
    if cmd.prog == 'tr' and len(args) == 2 and len(args[0]) == len(args[1]) and '-' not in args[0]:
        return text.translate(str.maketrans(args[0], args[1]))
    if cmd.prog == 'xxd' and '-r' in args:
        try:
            return bytes.fromhex(re.sub(r'\s', '', text)).decode('utf-8', 'replace')
        except ValueError:
            return None
    return None


def _printf_escapes(text):
    def one(m):
        if m.group(1):
            return chr(int(m.group(1), 16))
        if m.group(2):
            return chr(int(m.group(2), 8) & 0xff)
        return _ANSI.get(m.group(3), m.group(0))
    return re.sub(r'\\(?:x([0-9a-fA-F]{1,2})|0?([0-7]{1,3})|(.))', one, text, flags=re.S)


def decode64(text):
    if text is None or UNKNOWN in text:
        return None
    try:
        return base64.b64decode(re.sub(r'\s', '', text) + '==').decode('utf-8', 'replace')
    except (binascii.Error, ValueError):
        return None


def stdin_text(cmd, reader):
    """Known stdin of a command: a here-document, here-string, or the pipe before it."""
    for op, body in reversed(cmd.redirs):
        if op == '<<' or op == '<<<':
            return None if body is None else str(body) + ('\n' if op == '<<<' else '')
        if op == '<' and body is not None:
            return reader.files.get(_file_key(body, cmd.base, reader.dialect)) if reader else None
    if cmd.producers and len(cmd.producers) <= 30:        # each step asks the one before it
        last = next((c for c in reversed(cmd.producers) if isinstance(c, Command)), None)
        parts = [known_output(last, reader)]
        if parts[0] is None and last is not None and last.prog == '' and len(last.words) == 0:
            return None
        if parts[0] is None and last is not None and len(last.words) == 1 and last.dialect == 'ps' and (
                last.words[0].lit or re.search(r'\s', last.words[0])):
            return str(last.words[0])
        return parts[0]
    return None


# --- paths ------------------------------------------------------------------

NULL_NAMES = frozenset({'/dev/null', '/dev/stdout', '/dev/stderr', '/dev/tty', '/dev/stdin', 'nul', '$null', 'con', '-', ''})


def is_null(text):
    low = str(text).strip().casefold()
    return low in NULL_NAMES or low.startswith(('/dev/fd/', '/proc/self/fd', '&'))


def native(text, dialect='bash'):
    """Host spelling of a shell path: /c/x, /mnt/c/x, /cygdrive/c/x, /tmp, ~, file:."""
    text = str(text).strip()
    if text.startswith(SCRATCH):
        return tempfile.gettempdir() + '/eif-mktemp' + text[1:].replace(SCRATCH, '')
    if text == '~' or text.startswith(('~/', '~\\')):
        text = os.path.expanduser('~') + text[1:]
    if text[:5].casefold() == 'file:':
        text = re.sub(r'^file:/{0,3}', '/' if re.match(r'^file:/{2,3}[^/A-Za-z]', text, re.I) else '', text, flags=re.I)
    text = re.sub(r'^(?:Microsoft\.PowerShell\.Core\\)?FileSystem::', '', text, flags=re.I)
    if WINDOWS:
        m = re.match(r'^/(?:mnt/|cygdrive/)?([A-Za-z])(?=/|$)', text)
        if m:
            text = m.group(1) + ':' + (text[m.end():] or '/')
        elif re.match(r'^/tmp(?=/|$)', text):
            text = tempfile.gettempdir() + text[4:]
    return text


def join_path(base, target, dialect='bash'):
    """Directory after `cd target`; None when it cannot be shown."""
    text = native(target, dialect)
    if UNKNOWN in text or text == '-':
        return None
    try:
        path = Path(text)
        if path.is_absolute():
            return path
        return None if base is None else Path(base) / path
    except (ValueError, OSError):
        return None


def _file_key(target, base, dialect):
    path = join_path(base, target, dialect)
    return os.path.normcase(os.path.normpath(str(path))) if path is not None else '?' + str(target)


def guess_dialects(text):
    """Readings to judge when the hook does not say which shell will run it."""
    # What a Bash here-document says is not a sign of PowerShell.
    text = re.sub(r'''(?s)<<-?[ \t]*(['"]?)(\w+)\1([^\n]*)\n.*?\n[ \t]*\2(?=\s|$)''', r'<<\2\3', text)
    ps = re.search(r'''(?ix)(?:^|[\s;|({])(?:get|set|remove|new|add|out|copy|move|invoke|start|stop|test|select|where|foreach|join|write|clear|rename)-[a-z]+\b
        |\$env:|\$\w+\s*=|@['"]\r?\n|\[(?:system\.)?io\.''', text)
    if ps:
        return ('ps',)
    if re.search(r'(?m)<<-?\s*[\'"]?\w+|\bdone\b|\bfi\b|\$\(|\bexport\s|^\s*\w+=\S*\s+\S|/dev/null|2>&1', text):
        return ('bash',)
    if '\\' in text or '`' in text or '%' in text:
        return ('bash', 'ps') if not re.search(r'%[\w~%*]', text) else ('bash', 'ps', 'cmd')
    return ('bash',)


def read_commands(text, dialect, base):
    """Every Command and Code the shell text would run, in order."""
    reader = Reader(dialect, base)
    reader.run(text)
    if getattr(reader, 'waiting', None):
        reader.settle_stdin()
    return reader.sink
