"""The six blocks of the lean enforcement profile. Everything else runs.

  B1 PROTECTED_DATABASE_WRITE / _FLAG   writes or migrations on a protected
                                        database without an operator grant
  B2 ACTION_FORCE_VCS, DESTRUCTIVE_*    destructive git or file operations
  B3 SECRET_STAGE                       staging or committing secrets or dumps
  B4 PROTECTED_BRANCH_PUSH              pushes to protected branches
  B5 CONTROL_PLANE_PROTECTED            changes to the guard's own files
  B6 FOREIGN_PATH                       writes outside the project folders

`Judge.shell`, `Judge.file` and `Judge.mcp` return (code, message) for a block
and None otherwise. `Judge.notes` collects advisories. eif_guard.py calls this
module before any session bookkeeping, so a clear verdict stands even when
bookkeeping is slow or broken. eif_shell.py turns shell text into commands; the
judgement here is about what each command would change, never about words that
merely occur in it.

Temp folders are scratch space, not "outside the project": a write to the OS
temp folder is allowed and noted.
"""
from __future__ import annotations
import fnmatch, glob, io, os, re, shlex, stat, subprocess, tempfile
from pathlib import Path

NT = os.name == 'nt'


class Judge:
    def __init__(self, guard, shell, root, data, policy, roots, base, grants=True):
        self.g, self.sh = guard, shell
        self.root, self.data, self.policy = root, data, policy
        self.roots = [Path(r) for r in roots]
        self.base = Path(base) if base is not None else Path(root)
        self.grants = grants
        self.notes = []
        self.rules = guard.enforcement(policy)
        self.temp = self._temp_roots()
        self.switched = {}
        self.made = {}          # file an earlier part of this command writes -> its text, its source Path, or None
        self.masks = {}
        self.server = ''
        self.context, self.settings, self.now = set(), {}, {}

    # -- small helpers --

    def allowed(self, name):
        return self.g.action_allowed(self.policy, name)

    def note(self, code, message, enforcement='advisory', **extra):
        if len(self.notes) < 100 and not any(n['reason_code'] == code and n['message'] == message for n in self.notes):
            self.notes.append({'reason_code': code, 'message': message, 'enforcement': enforcement, **extra})

    def _temp_roots(self):
        out = []
        try:
            usual = tempfile.gettempdir()
        except OSError:             # no folder there can be written
            usual = None
        for value in (usual, os.environ.get('TEMP'), os.environ.get('TMP'), os.environ.get('TMPDIR'),
                      None if NT else '/tmp', None if NT else '/var/tmp', None if NT else '/dev/shm'):
            if not value:
                continue
            try:
                path = Path(value).resolve()
            except OSError:
                continue
            # A TEMP that is a drive root or a home folder would make everything scratch.
            if len(path.parts) >= 2 and path not in out and path != Path(os.path.expanduser('~')).resolve():
                out.append(path)
        return out

    def path(self, text, base=None):
        """Resolved target of a shell word: a Path, or None when it cannot be shown."""
        raw = self.sh.native(str(text).strip().strip('\'"') or '.')
        if self.sh.UNKNOWN in raw:
            return None
        if NT:
            raw = re.sub(r'^\\\\[?.]\\(?:UNC\\)?(?=[A-Za-z]:)', '', raw.replace('/', '\\'))
            raw = re.sub(r'(?<=[^:\\])::?\$?[A-Za-z_]*$', '', raw) if raw.count(':') > (1 if raw[1:2] == ':' else 0) else raw
            raw = '\\'.join(p.rstrip(' .') if p.strip('. ') else p for p in raw.split('\\'))
            if re.match(r'^[A-Za-z]:(?![\\/])', raw):
                raw = raw[:2] + '\\' + raw[2:]
        try:
            path = Path(raw)
            if not path.is_absolute():
                if base is None:
                    return None
                path = Path(base) / path
            return path.resolve()
        except (OSError, ValueError, RuntimeError):
            return None

    def paths(self, text, base):
        """Every path a word names; a glob is expanded (its folder when nothing matches)."""
        if any(c in text for c in '*?[') and (getattr(text, 'glob', True)):
            head = re.split(r'[*?\[]', str(text), maxsplit=1)[0]
            folder = self.path(re.sub(r'[^\\/]*$', '', head) or '.', base)
            if folder is None:
                return [None]
            pattern = self.sh.native(str(text))
            if self.sh.UNKNOWN in pattern:
                return [folder]
            if not os.path.isabs(pattern):
                pattern = os.path.join(str(base), pattern) if base is not None else pattern
            found = []
            try:
                for i, hit in enumerate(glob.iglob(pattern, recursive='**' in pattern, include_hidden=True)):
                    if i >= 200:
                        found.append(folder)
                        break
                    found.append(Path(hit).resolve())
            except (OSError, ValueError, re.error):
                return [folder]
            return found or [folder / '\x02no-match']
        return [self.path(text, base)]

    def rel(self, path):
        """Path inside a declared root as a POSIX relative string, else None."""
        for root in self.roots:
            try:
                return Path(path).relative_to(root).as_posix()
            except ValueError:
                pass
            if NT:
                a, b = os.path.normcase(str(path)), os.path.normcase(str(root))
                if a == b:
                    return '.'
                if a.startswith(b + '\\'):
                    return str(path)[len(b) + 1:].replace('\\', '/')
        return None

    def in_temp(self, path):
        a = os.path.normcase(str(path))
        return any(a == os.path.normcase(str(t)) or a.startswith(os.path.normcase(str(t)) + os.sep) for t in self.temp)

    def governed(self, rel):
        """A control-plane file, at this root or in one of its linked worktrees."""
        if rel is None:
            return False
        if self.g._names_control_plane(rel, self.policy) or re.search(r'(?:^|/)\.git/hooks/pre-push$', rel, re.I):
            return True
        inner = re.match(r'(?i)^\.worktrees/[^/]+/(\.cursor/(?:hooks|eif-)|\.eif/(?:program/|AUTONOMY|PROJECT_M|ENVIRONMENT_P))', rel)
        return bool(inner)

    def holds_governed(self, rel):
        """A folder that contains control-plane files (deleting or moving it changes them)."""
        if rel is None:
            return False
        low = rel.rstrip('/').casefold()
        if low in {'', '.'}:
            return True
        names = list(self.policy.get('control_plane_paths') or []) + list(self.g.CONTROL_PLANE_DEFAULTS)
        return any(str(p).replace('\\', '/').casefold().startswith(low + '/') for p in names) or low == '.git' or low == '.git/hooks'

    # -- one write target --

    def write(self, path, what, folder=False):
        """Judge one resolved write target. None path = cannot be shown."""
        if path is None:
            self.note('FOREIGN_PATH', f'{what}: the target cannot be shown before the command runs')
            return None
        rel = self.rel(path)
        if rel is not None:
            if self.governed(rel):
                return self.control(rel, what)
            if self.g.matches(rel, self.policy.get('protected_paths') or []):
                self.note('PROTECTED_PATH', f'{what} writes protected path {rel}')
            self.made.setdefault(path, None)
            return None
        if self.in_temp(path):
            self.note('FOREIGN_PATH', f'{what} writes to the temp folder')
            return None
        return 'FOREIGN_PATH', (f'{what} writes outside the project folders: {self.show(path)}. Write inside the project '
                                'or to the temp folder; the operator can add a folder to the project manifest')

    def show(self, path):
        text = str(path)
        home = os.path.expanduser('~')
        return '~' + text[len(home):] if os.path.normcase(text).startswith(os.path.normcase(home)) else text

    def control(self, rel, what):
        return 'CONTROL_PLANE_PROTECTED', (f'{what} would change {rel}, one of the guard\'s own files. Reading it is '
                                           'allowed; only the operator or the EIF tools may change it')

    # -- file tools --

    def file(self, tool, path_text, identity):
        """Write / Delete tool. `identity` is the guard's own resolution of the target."""
        path = identity if identity is not None else self.path(path_text, self.base)
        if path is None:
            return 'FOREIGN_PATH', f'{tool} target cannot be resolved to one path; use a full path inside the project'
        if NT:
            path = self.path(str(path), self.base) or path
        hit = self.write(path, f'the {tool} tool')
        if hit or tool != 'Delete':
            return hit
        return self.delete(path, True, 'the Delete tool')

    # -- shell --

    def shell(self, cmd, dialect=None):
        items = []
        dialects = (dialect,) if dialect else self.sh.guess_dialects(cmd)
        for reading in dialects:
            self.context, self.settings, self.now = set(), {}, {}
            items = self.sh.read_commands(cmd, reading, self.base)
            hit = self.items(items)
            if hit:
                return hit
        return None

    def items(self, items):
        self.items_now = items
        for item in items:
            self.database_context(item)
            hit = self.code(item) if isinstance(item, self.sh.Code) else self.command(item)
            if hit:
                return hit
        return None

    WHATIF = frozenset('''set-content add-content clear-content out-file new-item remove-item move-item copy-item rename-item set-item
compress-archive expand-archive
rm del ri rd rmdir erase cp copy cpi mv mi move ren rni sc ac ni clc si'''.split())

    def command(self, c):
        words = c.words
        if words and words[0] == self.sh.UNKNOWN and len(words) == 1:
            if c.text in {'nesting too deep', 'unreadable encoded command', 'text of unknown origin piped into a shell'}:
                return 'SHELL_DENY', f'{c.text}: this command cannot be shown to be free of a blocked action'
        dumped = c.prog in self.DUMPS or any(isinstance(p, self.sh.Command) and p.prog in self.DUMPS for p in c.producers)
        for op, target in c.redirs:
            if op in {'>', '>>'} and target is not None and not self.sh.is_null(target):
                for path in self.paths(target, c.base):
                    hit = self.write(path, 'a redirection')
                    if hit:
                        return hit
                    if op == '>>' and isinstance(self.made.get(path), str):
                        self.made[path] += str(self.sh.known_output(c, None) or c.stdin or '')
                    elif path in self.made:
                        self.made[path] = 'PGDMP' if dumped else self.sh.known_output(c, None) or c.stdin or (
                            str(words[0]) if c.dialect == 'ps' and len(words) == 1 else self.made[path])
        if not words:
            return None
        prog = c.prog
        if c.dialect == 'ps' and prog in self.WHATIF and any(re.fullmatch(r'(?i)-(?:wh\w*|wi)(?::\$?true)?', w) and not getattr(w, 'lit', False) for w in words[1:]):
            return None                 # PowerShell only says what it would do
        for rule in (self.operator_cli, self.git, self.deletes, self.writes, self.dotnet, self.database, self.elsewhere):
            hit = rule(c, prog)
            if hit:
                return hit
        if dumped and prog in {'tee', 'tee-object', 'out-file', 'set-content', 'sc'}:
            for w in words[1:]:
                path = self.path(w, c.base) if not str(w).startswith('-') else None
                if path in self.made:
                    self.made[path] = 'PGDMP'
        self.reads(c)
        return None

    ELSEWHERE_VALUES = frozenset('''-e --env -u --user -w --workdir --env-file --detach-keys --index -v --volume -p --publish --name
--network --entrypoint -h --hostname --label -l --mount -f --file --project-name --profile --project-directory --env-from-file -n --namespace
--context -c --container -i -o -F -J -L -R -D -b -m -S --platform --add-host --restart --memory --cpus'''.split())

    def elsewhere(self, c, prog):
        """A command run in a container or on another host. Its paths are not this
        machine's, but the database it reaches can be the protected one. Also the
        data volumes a container host deletes."""
        words = c.words
        if prog in {'docker', 'podman', 'nerdctl', 'docker-compose', 'kubectl', 'oc'}:
            low = [str(w) for w in words[1:]]
            plain = self.no_options(words[1:], self.ELSEWHERE_VALUES)
            verbs = [str(w) for w in plain[:3]]
            if not self.allowed('destructive_data') and (
                    (verbs[:1] == ['volume'] and verbs[1:2] and verbs[1] in {'rm', 'remove', 'prune'})
                    or (verbs[:2] == ['system', 'prune'] and '--volumes' in low)
                    or ('down' in verbs[:2] and {'-v', '--volumes'} & set(low))):
                return 'ACTION_DESTRUCTIVE_DATA', f'{prog} would delete data volumes'
            at = next((i for i, w in enumerate(words) if w in {'exec', 'run'}), None)
            if at is None:
                return None
            sets, i = [], at + 1
            while i < len(words) and words[i].startswith('-') and words[i] != '--':
                w = str(words[i])
                if w in {'-e', '--env'} and i + 1 < len(words):
                    sets.append(str(words[i + 1]))
                elif w.startswith('--env='):
                    sets.append(w[6:])
                i += 2 if w in self.ELSEWHERE_VALUES and not (w == '-i' or prog in {'kubectl', 'oc'} and w == '-t') else 1
            rest = words[i + 1:]                    # after the container, service or image
            if '--' in words[at:]:
                rest = words[words.index('--', at) + 1:]
            text = ' '.join(shlex.quote(str(w)) for w in [*(['env', *[s for s in sets if '=' in s]] if sets else []), *rest])
        elif prog in {'ssh', 'plink'}:
            rest = self.no_options(words[1:], self.ELSEWHERE_VALUES)[1:]
            text = ' '.join(str(w) for w in rest)
        else:
            return None
        if not rest or not self.rules['protected_databases']:
            return None
        saved, inner = self.items_now, self.sh.read_commands(text, 'bash', c.base)
        self.items_now = [*saved, *inner]
        try:
            for item in inner:
                if isinstance(item, self.sh.Code):
                    hit = self.code_database(item, item.text)
                else:
                    if item is inner[-1] and item.stdin is None:
                        item.stdin, item.piped, item.producers = c.stdin, c.piped, c.producers
                        item.redirs = item.redirs + [(op, t) for op, t in c.redirs if op == '<']
                    hit = self.database(item, item.prog)
                if hit:
                    return hit
        finally:
            self.items_now = saved
        return None

    def reads(self, c):
        """Note a path argument outside the project. Reading there is allowed; the
        program itself may live anywhere (pg_dump, git), so word 0 is no target."""
        for w in [*c.words[1:], *(t for op, t in c.redirs if op == '<' and t is not None)]:
            text = str(w)
            if len(text) > 300 or self.sh.UNKNOWN in text or not re.match(
                    r'(?:[A-Za-z]:[\\/]|/(?!/)[\w.~-]+/|~[\\/]|\.\.(?:[\\/]|$))', text) or re.search(
                    r'[\t\r\n\'"<>|{}^$]' if re.match(r'[A-Za-z]:[\\/]', text) else r'[\s\'"<>|{}()^$]', text):
                continue
            path = self.path(text, c.base)
            if path is None or self.rel(path) is not None or self.in_temp(path):
                continue
            if text.startswith('/') and not path.exists():
                continue            # an API route or pattern, not a file
            self.note('FOREIGN_PATH', f'{c.prog or "command"} names a path outside the project folders: {self.show(path)}')
            return

    # B5: the guard's operator commands are not for the agent.
    OPERATOR = frozenset({'eif_guard', 'session_grant', 'session_retry', 'install_project', 'update_guard', 'compile_policy'})

    def operator_cli(self, c, prog):
        low = [str(w).replace('\\', '/').casefold() for w in c.words]
        names = [re.sub(r'\.(?:py|cmd|sh|ps1)$', '', w.rsplit('/', 1)[-1]) for w in low]
        if not self.sh.PYTHONS.match(prog) and names[0] not in self.OPERATOR:
            return None             # a search or a copy that names them does not run them
        if '-m' in low[:6] and names[low.index('-m') + 1:low.index('-m') + 2] in (['pytest'], ['unittest'], ['coverage']):
            return None
        at = next((i for i, n in enumerate(names) if n in {'install_project', 'update_guard', 'compile_policy'}), None)
        if at is not None and not {'-h', '--help'} & set(low[at + 1:]):
            for w in c.words[at + 1:]:      # another project, such as a scratch copy, is not this guard
                path = self.path(w, c.base) if not str(w).startswith('-') and str(w) not in {'install', 'upgrade', 'recover', 'undo'} else None
                if path is not None and any(self.inside(path, r) and (path / '.cursor/hooks').is_dir() and self.inside(r, path) for r in self.roots):
                    return self.control('the installed guard or its policy', names[at])
        at = next((i for i, n in enumerate(names) if n == 'eif_guard'), None)
        if at is not None and any(w.split('=', 1)[0] in {'--acknowledge', '--grant', '--revoke-grant'} for w in low[at + 1:]):
            return 'CONTROL_PLANE_PROTECTED', ('operator acknowledgement and grants are not available through the agent shell; '
                                               'the operator runs them in their own terminal')
        at = next((i for i, n in enumerate(names) if n in {'session_grant', 'session_retry'}), None)
        if at is not None and not {'-h', '--help'} & set(low[at + 1:]):
            verb = ([w for w in low[at + 1:] if not w.startswith('-')] + ['', ''])[1]       # <project> <verb>
            if verb not in {'list', 'report'}:
                return 'CONTROL_PLANE_PROTECTED', 'operator session tools are not available through the agent shell'
        return None

    # ---- git: B2, B3, B4, B5, B6 ----

    def git_parts(self, c):
        parts = self.g._git_parts(c.words)
        if not parts:
            return None
        cdirs, sub, args = parts
        config = {}
        words = c.words[:len(c.words) - len(args)]         # git's own options stand before the subcommand
        repo, tree = c.base, None
        for i, w in enumerate(words[1:-1], 1):
            if w == '-c' and '=' in words[i + 1]:
                key, value = words[i + 1].split('=', 1)
                key = key.casefold()
                config[key] = config[key] + '\n' + value if key.startswith('remote.') and key in config else value
            if w == '--work-tree' or w == '--git-dir':
                target = self.path(words[i + 1], c.base)
                repo = target.parent if target is not None and target.name == '.git' else target
                tree = target if w == '--work-tree' else tree
        for w in words[1:]:
            m = re.match(r'--(work-tree|git-dir)=(.+)', w)
            if m:
                target = self.path(m.group(2), c.base)
                repo = target.parent if target is not None and target.name == '.git' else target
                tree = target if m.group(1) == 'work-tree' else tree
        repo = tree if tree is not None else repo           # its files are in the work tree, whichever option comes last
        for d in cdirs:
            repo = self.sh.join_path(repo, d, c.dialect)
        for key in ('GIT_WORK_TREE', 'GIT_DIR'):
            if c.env.get(key):
                target = self.path(c.env[key], c.base)
                repo = target.parent if target is not None and target.name == '.git' else target
        return repo, sub, list(args), config

    def query(self, repo, *args):
        return self.g._lean_git(repo, *args)

    GIT_KNOWN = frozenset('''add am apply archive bisect blame branch bundle cat-file check-attr check-ignore checkout checkout-index
cherry cherry-pick clean clone commit commit-graph commit-tree config count-objects credential describe diff diff-files diff-index
diff-tree difftool fast-export fast-import fetch filter-branch filter-repo for-each-ref format-patch fsck gc grep hash-object help
index-pack init lfs log ls-files ls-remote ls-tree maintenance merge merge-base merge-file merge-tree mergetool mv name-rev notes
pack-objects prune prune-packed pull push range-diff read-tree rebase reflog remote repack replace request-pull rerere reset restore
rev-list rev-parse revert rm send-pack shortlog show show-branch show-ref sparse-checkout stage stash status stripspace submodule switch
symbolic-ref tag unpack-objects update-index update-ref var verify-commit verify-pack verify-tag version whatchanged worktree
write-tree'''.split())

    GIT_READS = frozenset('''log diff show status blame ls-files ls-tree cat-file rev-parse grep shortlog describe check-ignore
check-attr show-ref for-each-ref rev-list merge-base ls-remote count-objects name-rev var version help fetch diff-tree diff-index
diff-files range-diff cherry whatchanged verify-commit verify-tag fsck show-branch'''.split())

    GIT_OUTPUT = frozenset('diff log show diff-tree diff-index diff-files whatchanged range-diff stash reflog checkout-index'.split())

    # Short options that take a value: what is attached after them is that value.
    GIT_VALUED = {'push': 'o', 'clean': 'e', 'checkout': 'bB', 'switch': 'cC', 'commit': 'mFCctSu', 'branch': 'u', 'tag': 'mFu', 'restore': 'sU',
                  'stash': 'm', 'merge': 'mXsSF', 'rebase': 'xsXCS', 'reset': 'U', 'cherry-pick': 'mSX', 'revert': 'mSX', 'pull': 'sXS'}

    def letters(self, sub, flags):
        """Every short option given, without attached values: -fdx, -am"text"."""
        valued, out = self.GIT_VALUED.get(str(sub), ''), ''
        for f in map(str, flags):
            for ch in re.match(r'-?([A-Za-z]*)', f).group(1) if not f.startswith('--') else '':
                out += ch
                if ch in valued:
                    break
        return out

    def dry(self, flags, sub=''):
        """The last of --dry-run / -n and --no-dry-run decides."""
        found = False
        for f in map(str, flags):
            if re.fullmatch(r'--no-dry(?:-(?:r(?:un?)?)?)?', f):
                found = False
            elif re.fullmatch(r'--dry(?:-(?:r(?:un?)?)?)?', f) or 'n' in self.letters(sub, [f]):
                found = True
        return found

    def tip(self, repo, name):
        """Commit of a local branch, '' when there is none."""
        try:
            return self.query(repo, 'rev-parse', '--verify', '-q', f'refs/heads/{name}').strip()
        except Exception as exc:
            return '' if ' exited 1' in str(exc) else 'unknown'

    def staged_work(self, repo):
        """Something is staged, and no merge is under way that a reset would only undo."""
        try:
            if self.query(repo, 'rev-parse', '--verify', '-q', 'MERGE_HEAD').strip():
                return False
        except Exception:
            pass
        try:
            return bool(self.query(repo, 'diff', '--cached', '--name-only').strip())
        except Exception:
            return True

    def drops(self, repo, name, start):
        """Moving branch `name` to `start` would leave commits of it on no branch."""
        old = self.tip(repo, name)
        if not old:
            return False
        try:
            self.query(repo, 'merge-base', '--is-ancestor', old, str(start or 'HEAD'))
            return False
        except Exception:
            return True

    def git(self, c, prog):
        if prog != 'git':
            return None
        parts = self.git_parts(c)
        if not parts:
            return None
        repo, sub, args, config = parts
        if args[:1] and str(args[0]) == '--help':
            return None             # shows the manual page
        depth = 0
        while sub not in self.GIT_KNOWN and depth < 4:
            alias = config.get('alias.' + sub)
            if alias is None:
                try:
                    alias = self.query(repo or self.root, 'config', '--get', 'alias.' + sub).strip()
                except Exception:
                    alias = None
            if not alias:
                break
            depth += 1
            if alias.startswith('!'):
                return self.items(self.sh.read_commands(alias[1:] + ' ' + ' '.join(args), 'bash', repo or self.root))
            inner = [w for x in self.sh.read_commands(alias, 'bash', repo or self.root) if isinstance(x, self.sh.Command) for w in x.words]
            if not inner:
                break
            sub, args = str(inner[0]), inner[1:] + args
        if repo is not None:
            try:
                repo = Path(repo).resolve()
            except OSError:
                pass
        where = repo if repo is not None else self.root
        if sub in {'checkout', 'switch'}:           # -Btopic is -B topic
            args = [x for a in args for m in [re.fullmatch(r'(-[bB])(.+)' if sub == 'checkout' else r'(-[cC])(.+)', str(a))]
                    for x in ([self.sh.word(m.group(1)), self.sh.word(m.group(2))] if m else [a])]
        flags, paths = self.g._split_git_args(args, frozenset({'-m', '--message', '-b', '-B', '--source', '-s', '--conflict', '-c', '-C'}))
        long = [str(f).split('=', 1)[0] for f in flags if str(f).startswith('--')]
        short = self.letters(sub, flags)

        def has(name, letters=''):
            return any(len(f) > 3 and name.startswith(f) for f in long) or any(x in short for x in letters)

        why = None
        if sub in {'push', 'send-pack'}:
            hit = self.push(where, sub, args, config, c)
            if hit:
                return hit
        elif sub == 'reset':
            if has('--hard') or '--h' in long:
                why = 'git reset --hard'
            elif has('--merge') and self.staged_work(where):
                why = 'git reset --merge (drops what is staged)'
        elif sub == 'clean':
            forced = 'f' in short or has('--force')
            if not forced and not self.dry(flags, sub):
                try:
                    free = config.get('clean.requireforce') or self.query(where, 'config', '--get', 'clean.requireForce').strip()
                except Exception:
                    free = ''
                forced = free.casefold() in {'false', 'no', 'off', '0'}
            if forced and not self.dry(flags, sub):
                why = 'git clean'
        elif sub == 'branch':
            if 'D' in short or (('d' in short or has('--delete')) and ('f' in short or has('--force'))):
                why = 'git branch force delete'
            elif ('f' in short or has('--force')) and paths and not has('--list') and self.tip(where, paths[0]):
                why = 'git branch --force (moves a branch and drops its commits)'
            elif ('M' in short or 'C' in short) and paths and self.tip(where, paths[-1]) and not (
                    len(paths) > 1 and str(paths[0]).casefold() == str(paths[-1]).casefold()):
                why = f'git branch -M/-C (overwrites the existing branch {paths[-1]})'
        elif sub in {'checkout', 'switch'}:
            if not any(str(a) == '--' for a in args):
                named = next((str(args[i + 1]) for i, a in enumerate(args[:-1]) if str(a) in {'-b', '-B', '-c', '-C'}), None)
                named = named or (str(paths[0]) if len(paths) == 1 else None)
                if named:           # a later `git push` in this command pushes that branch
                    self.switched[str(self.top(where))] = named
            forced = next((i for i, a in enumerate(args[:-1]) if str(a) in ({'-B'} if sub == 'checkout' else {'-C', '--force-create'})), None)
            if 'f' in short or (has('--force') and forced is None) or has('--discard-changes'):
                why = f'git {sub} --force'
            elif forced is not None and self.drops(where, args[forced + 1], next((a for a in args[forced + 2:] if not str(a).startswith('-')), None)):
                why = f'git {sub} {args[forced]} (moves {args[forced + 1]} and drops its commits)'
            elif sub == 'checkout':
                hit = self.discard(where, args, paths, c, sub)
                if hit:
                    return hit
        elif sub in {'restore', 'checkout-index'}:
            staged_only = (has('--staged') or 'S' in short) and not (has('--worktree') or 'W' in short)
            if sub == 'checkout-index' and ('f' in short or has('--force')):
                if 'a' in short or has('--all'):
                    why = 'git checkout-index --force --all'
                else:
                    hit = self.discard(where, args, paths, c, sub)
                    if hit:
                        return hit
            elif not staged_only and sub == 'restore':
                hit = self.discard(where, args, paths, c, sub)
                if hit:
                    return hit
        elif sub == 'read-tree':
            if has('--reset') or 'u' in short and 'm' not in short:
                why = 'git read-tree --reset'
        elif sub == 'stash':
            if paths[:1] and paths[0] in {'drop', 'clear'}:
                why = f'git stash {paths[0]}'
            for p in paths[1:] if paths[:1] and paths[0] in {'push', 'save'} else ():
                rel = self.rel(self.path(p, repo or c.base) or '')
                if self.governed(rel) or (rel is not None and rel != '.' and self.holds_governed(rel) and self.dirty(where, self.path(p, repo or c.base))):
                    return self.control(rel, 'git stash')
        elif sub == 'reflog':
            if paths[:1] and paths[0] in {'expire', 'delete'} and not self.dry(flags, sub):
                why = f'git reflog {paths[0]}'
        elif sub == 'gc':
            if any(re.match(r'--prune=(?:now|all|0)', str(f)) for f in flags):
                why = 'git gc --prune=now'
        elif sub == 'prune' or sub in {'filter-branch', 'filter-repo'}:
            why = None if 'n' in short or has('--dry-run') else f'git {sub}'
        elif sub == 'update-ref':
            if 'd' in short or '--stdin' in long:
                why = 'git update-ref -d'
            elif paths and any(str(paths[0]).casefold() == 'refs/heads/' + b.casefold() for b in self.rules['protected_branches']):
                why = f'git update-ref of protected branch {paths[0]}'
        elif sub == 'worktree':
            hit = self.worktree(where, c, args)
            if hit:
                return hit
        elif sub == 'config':
            hit = self.git_config(args, flags, paths, has, repo or c.base)
            if hit:
                return hit
        elif sub == 'rm':
            if not has('--cached') and not self.dry(flags, sub):
                for p in paths:
                    for path in self.paths(p, repo or c.base):
                        rel = self.rel(path) if path is not None else None
                        if self.governed(rel) or (rel is not None and ('r' in short) and self.holds_governed(rel)):
                            return self.control(rel, 'git rm')
                if ('f' in short or has('--force')) and 'r' in short and any(str(p).rstrip('/\\') in {'.', '*', ':', ''} for p in paths):
                    why = 'git rm -rf of the whole tree'
                elif ('f' in short or has('--force')) and not self.dry(flags, sub) and any(
                        self.dirty(where, self.path(p, repo or c.base)) for p in paths if self.path(p, repo or c.base) is not None):
                    why = 'git rm --force of files with uncommitted changes'
        elif sub == 'mv' and not self.dry(flags, sub):
            for p in paths:
                rel = self.rel(self.path(p, repo or c.base) or '')
                if self.governed(rel) or (rel is not None and self.holds_governed(rel)):
                    return self.control(rel, 'git mv')
            if len(paths) > 1 and self.g.secret_publish_name(str(paths[-1])) and not self.g.secret_publish_name(str(paths[0])):
                return 'SECRET_STAGE', f'git mv would stage {paths[-1]}: its name marks a secret or a data dump. Use another name'
        elif sub == 'apply' or sub == 'am':
            reports = not has('--apply') and (has('--stat') or has('--numstat') or has('--summary'))
            if not has('--check') and not reports:
                below = self.option(args, '--directory')
                below = self.rel(self.path(below, repo or c.base) or '') if below is not None else None
                if below is not None and below != '.' and (self.governed(below) or self.holds_governed(below)):
                    return self.control(below, 'git ' + sub)
                hit = self.patch(c, paths, repo or c.base, 'git ' + sub)
                if hit:
                    return hit
        elif sub in {'clone', 'init', 'archive', 'bundle', 'format-patch'}:
            hit = self.git_outputs(c, sub, args, flags, paths)
            if hit:
                return hit
        skip = False
        for i, a in enumerate(args if sub in self.GIT_OUTPUT else ()):        # readers that also write a file
            if skip or a == '--':
                if not skip:
                    break
                skip = False
                continue
            skip = str(a) in {'--grep', '--author', '--committer', '-S', '-G', '-m', '--message', '--since', '--until', '--format'}
            named = args[i + 1] if a == '--output' and i + 1 < len(args) else self.sh.word(a[9:]) if a.startswith('--output=') else None
            if named is None and sub == 'checkout-index' and str(a).startswith('--prefix='):
                named = self.sh.word(str(a)[9:])
            if named is not None:
                for path in self.paths(named, repo or c.base):
                    hit = self.write(path, 'git ' + sub)
                    if hit:
                        return hit
        if why and not self.allowed('force_vcs'):
            return 'ACTION_FORCE_VCS', f'{why} can destroy work and is not granted. Ask the operator to run it, or keep the work first'
        shows = any(has(x) for x in ('--dry-run', '--short', '--porcelain', '--long', '--null')) or 'z' in short      # a commit that is only shown
        if sub in {'add', 'stage', 'commit', 'update-index'} and not (sub == 'commit' and shows):
            hit = self.staged(where, sub, args, c)
            if hit:
                return hit
        if sub not in self.GIT_READS and not (sub == 'sparse-checkout' and paths[:1] == ['list']) and sub not in {'clone', 'init', 'push', 'archive', 'bundle', 'config', 'worktree', 'remote',
                                                     'branch', 'tag', 'notes', 'reflog', 'hash-object', 'submodule', 'lfs', 'stash',
                                                     'symbolic-ref', 'format-patch', 'gc', 'maintenance'} and repo is not None \
                and self.rel(repo) is None and not self.in_temp(repo) and sub in self.GIT_KNOWN and not (
                    sub == 'commit' and shows or sub == 'apply' and (has('--check') or not has('--apply') and (has('--stat') or has('--numstat') or has('--summary'))) or self.dry([f for f in flags if sub != 'commit' or str(f).startswith('--')], sub)):
            return 'FOREIGN_PATH', f'git {sub} would change a repository outside the project folders: {self.show(repo)}'
        if repo is not None and self.rel(repo) is None and not self.in_temp(repo):
            first = str(paths[0]) if paths else ''
            lists = has('--list', 'l') or any(has(x) for x in ('--contains', '--no-contains', '--merged', '--no-merged', '--points-at', '--verify', '--show-current'))
            if (sub in {'branch', 'tag'} and (paths or 'd' in short) and not lists and not ('v' in short and sub == 'tag')) \
                    or (sub == 'stash' and first not in {'list', 'show'}) or (sub == 'notes' and first not in {'', 'list', 'show'}) \
                    or (sub == 'remote' and first not in {'', 'show', 'get-url'}) or (sub == 'worktree' and first not in {'', 'list'}) \
                    or (sub == 'symbolic-ref' and len(paths) > 1) or (sub == 'fetch' and any(':' in str(p) for p in paths[1:])) or sub in {'gc', 'maintenance'} \
                    or (sub == 'config' and len(paths) > 1 and first not in {'get', 'list'} and not any(has(x) for x in ('--get', '--get-all', '--get-regexp', '--get-urlmatch', '--list'))):
                return 'FOREIGN_PATH', f'git {sub} would change a repository outside the project folders: {self.show(repo)}'
        return None

    def discard(self, repo, args, paths, c, sub):
        """checkout/restore of files: whole folders are destructive, guard files are governed."""
        words = [str(a) for a in args]
        after = words.index('--') if '--' in words else None
        specs = [a for a in args[after + 1:]] if after is not None else list(paths)
        if any(str(a).startswith('--pathspec-from-file') for a in args):
            return ('ACTION_FORCE_VCS', f'git {sub} of a path list can discard uncommitted work and is not granted') if not self.allowed('force_vcs') else None
        if sub == 'checkout' and after is None:
            if any(re.fullmatch(r'-[bB]|--orphan|--detach|-t|--track', w) for w in words):
                return None
            existing = [p for p in specs if str(p) in {'.', ':/', './'} or self.names_path(repo, p)]
            specs = existing
        for spec in specs:
            text = str(spec)
            top = re.match(r'^:(?:/|\(top[^)]*\))', text)
            text = text[top.end():] if top else text
            if any(ch in text for ch in '*?[') or re.match(r':(?:\(|[!^])', text):
                hit = self.discard_pattern(repo, sub, spec, text, self.top(repo) if top else repo)
                if hit:
                    return hit
                continue
            for path in self.paths(self.sh.word(text or '.', glob=getattr(spec, 'glob', False) or '*' in text), self.top(repo) if top else repo):
                rel = self.rel(path) if path is not None else None
                older = any(re.match(r'--source|-s', w) for w in words) if sub == 'restore' else sub == 'checkout' and bool(after)
                if self.governed(rel) or (older and rel is not None and rel != '.' and self.holds_governed(rel)):
                    return self.control(rel, f'git {sub}')
                if self.allowed('force_vcs'):
                    continue
                if path is None or text.rstrip('/\\') in {'', '.', '*'} or path.is_dir() or path.name.startswith('\x02'):
                    if rel is not None and rel not in {'.', ''} and not self.dirty(repo, path):
                        continue
                    if path is not None and path.name.startswith('\x02') and '*' not in text:
                        continue
                    return 'ACTION_FORCE_VCS', (f'git {sub} of {spec} discards every uncommitted change under it and is not granted. '
                                                'Name the single files, or commit or stash first')
        return None

    def discard_pattern(self, repo, sub, spec, text, base):
        """A Git pattern: `*` also matches in every folder below, so Git says once what it covers."""
        plain = re.sub(r'^:(?:\([^)]*\)|[!^]+)', '', text)
        for path in self.paths(self.sh.word(plain or '.', glob=True), base):
            if path is not None and self.governed(self.rel(path)):
                return self.control(self.rel(path), f'git {sub}')
        try:
            changed = self.present(self.query(repo, 'status', '--porcelain=v1', '-z', '--no-renames', '--untracked-files=no', '--', str(spec)))
        except Exception:
            changed = ['unknown', 'unknown']
        root = self.top(repo)
        named = next((r for r in (self.rel(root / str(p)) for p in changed) if self.governed(r)), None)
        if named:
            return self.control(named, f'git {sub}')
        if len(changed) > 1 or changed and plain.rsplit('/', 1)[-1] in {'', '*', '**', '*.*'}:
            return None if self.allowed('force_vcs') else ('ACTION_FORCE_VCS', (
                f'git {sub} of {spec} discards the uncommitted changes of every file it matches and is not granted. '
                'Name the single files, or commit or stash first'))
        return None

    def top(self, repo):
        """The root of the repository, which `:/` in a path means."""
        try:
            return Path(self.query(repo, 'rev-parse', '--show-toplevel').strip() or repo)
        except Exception:
            return repo

    def names_path(self, repo, p):
        try:
            return (Path(repo) / str(p)).exists()
        except (OSError, ValueError):
            return False

    def dirty(self, repo, path):
        try:
            return bool(self.query(repo, 'status', '--porcelain=v1', '-z', '--untracked-files=no', '--', str(path)).strip('\0'))
        except Exception:
            return True

    def worktree(self, repo, c, args):
        if not args:
            return None
        verb, rest = str(args[0]), args[1:]
        flags, paths = self.g._split_git_args(rest, frozenset({'-b', '-B', '--reason', '--expire'}))
        if verb == 'add' and paths:
            return self.write(self.path(paths[0], repo), 'git worktree add')
        if verb == 'move' and len(paths) > 1:
            return self.write(self.path(paths[1], repo), 'git worktree move')
        if verb == 'prune':
            text = [str(a) for a in rest]
            if '--expire=now' in text or 'now' in text:
                if not self.allowed('force_vcs'):
                    return 'ACTION_FORCE_VCS', 'git worktree prune --expire now is not granted'
        if verb == 'remove':
            path = self.path(paths[0], repo) if paths else None
            if path is None:
                return self.linked('<unknown worktree>', 'error', 'the worktree path is not shown literally')
            status, detail = self.g.linked_tree_scan(path)
            if status != 'clear':
                return self.linked(path, status, detail)
            if any(str(f) in {'-f', '--force', '-ff'} for f in flags) and not self.allowed('force_vcs'):
                try:
                    left = self.query(path, 'status', '--porcelain=v1', '-z', '--untracked-files=normal').strip('\0')
                except Exception:
                    left = 'unreadable' if path.exists() else ''
                if left:
                    return 'ACTION_FORCE_VCS', ('git worktree remove --force would delete uncommitted work in that worktree and is not '
                                                'granted. Commit or move the work, then remove it without --force')
        return None

    def git_config(self, args, flags, paths, has, base):
        reads = has('--get') or has('--list') or has('--get-all') or has('--get-regexp') or has('--get-urlmatch') or has('--show-origin') or '-l' in flags
        key = next((str(p).casefold() for p in paths if '.' in str(p)), '')
        verbs = {str(p) for p in paths[:1]}
        if reads or verbs & {'get', 'list'}:
            return None
        writes = len(paths) > 1 or has('--unset') or has('--add') or has('--unset-all') or has('--replace-all') or has('--remove-section')
        named = next((str(args[i + 1]) if str(a) in {'-f', '--file'} and i + 1 < len(args) else re.sub(r'^(?:--file=|-f)', '', str(a)) for i, a in enumerate(args)
                      if str(a) in {'-f', '--file'} or re.match(r'--file=|-f.', str(a))), None)
        if named is not None:
            values = [str(p) for p in paths if str(p) != named]
            key = next((v.casefold() for v in values if '.' in v), '')
            writes = len(values) > 1 or has('--unset') or has('--add') or has('--unset-all') or has('--replace-all') or has('--remove-section') or has('--rename-section')
            if not writes:
                return None
            path = self.path(named, base)
            if writes and key == 'core.hookspath' and path is not None and (path.parent.name == '.git' or '.git/worktrees/' in path.as_posix()):
                return self.control('git core.hooksPath (the pre-push check)', 'git config')
            return self.write(path, 'git config --file')
        if writes and key == 'core.hookspath':
            return self.control('git core.hooksPath (the pre-push check)', 'git config')
        if writes and (has('--global') or has('--system')):
            return 'FOREIGN_PATH', 'git config --global/--system writes outside the project folders; use the repository setting'
        return None

    def git_outputs(self, c, sub, args, flags, paths):
        words = [str(a) for a in args]
        target = None
        if sub == 'clone':
            values = {'-b', '--branch', '--depth', '-o', '--origin', '-u', '--reference', '-c', '--config', '-j', '--template', '--filter'}
            _f, real = self.g._split_git_args(args, frozenset(values))
            target = real[1] if len(real) > 1 else (re.sub(r'\.git$', '', re.split(r'[/\\:]', str(real[0]).rstrip('/\\'))[-1]) if real else None)
        elif sub == 'init':
            target = paths[0] if paths else '.'
        elif sub == 'bundle' and len(paths) > 1 and paths[0] == 'create':
            target = paths[1]
        else:
            for i, w in enumerate(words):
                if w in {'-o', '--output', '--output-directory'} and i + 1 < len(words):
                    target = args[i + 1]
                elif w.startswith(('--output=', '--output-directory=')):
                    target = w.split('=', 1)[1]
                elif sub in {'archive', 'format-patch'} and re.match(r'-o.', w):
                    target = w[2:]
        parts = self.git_parts(c)
        return self.write(self.path(target, parts[0] or c.base), f'git {sub}') if target is not None else None

    def patch(self, c, paths, base, what):
        """A patch that touches the guard's files, from a file or here-document."""
        texts = [c.stdin] if c.stdin else []
        for p in paths:
            path = self.path(p, base)
            try:
                if path is not None and path.is_file() and path.stat().st_size < 4_000_000:
                    texts.append(path.read_text(encoding='utf-8', errors='replace'))
            except OSError:
                pass
        for op, target in c.redirs:
            if op == '<' and target is not None:
                path = self.path(target, c.base)
                try:
                    texts.append(path.read_text(encoding='utf-8', errors='replace'))
                except (OSError, AttributeError):
                    pass
        for text in texts:
            for m in re.finditer(r'(?m)^(?:\+\+\+|---|rename to|rename from) "?(?:[ab]/)?([^\t\r\n"]+)', text):
                if m.group(1) != '/dev/null' and self.governed(m.group(1).strip()):
                    return self.control(m.group(1).strip(), what)
        return None

    # B4 (and the forced forms of B2)
    def push(self, repo, sub, args, config, c):
        g = self.g
        flags, positional = g._split_git_args(args, g._PUSH_VALUE)
        if self.dry(flags, sub):
            return None
        short = self.letters(sub, flags)
        long = [str(f).split('=', 1)[0] for f in flags if str(f).startswith('--')]
        protected = self.rules['protected_branches']
        text = [*map(str, flags), *map(str, positional)]       # not the text of a push option
        if any(self.sh.UNKNOWN in w for w in text):
            branch = next((w for w in text if self.sh.UNKNOWN in w), '')
            return ('PROTECTED_BRANCH_PUSH', 'the git push destination is a value that cannot be shown before the command runs; '
                    'name the remote and branch literally') if protected and branch else None
        specs = [p for p in positional[1:]]
        if any(str(f).split('=', 1)[0] == '--repo' for f in flags):
            specs = list(positional)        # the remote is named by the option
        specs = [self.sh.word('refs/tags/' + str(s)) if i and str(specs[i - 1]) == 'tag' else s for i, s in enumerate(specs)
                 if str(s) != 'tag' or i + 1 == len(specs)]                 # `tag v1` is one refspec
        named = self.option(args, '--repo')
        named = str(named if named is not None else positional[0] if positional else '').casefold()
        if sum(f == '--repo' for f in long) > 1:
            named = ''                      # every remote's settings count
        ours = lambda key: not named or key.split('.', 1)[1].rsplit('.', 1)[0].casefold() == named  # noqa: E731
        every = 'git push of all matching branches can update a protected branch; name the branch to push'
        # `--tags` without a refspec pushes tags only; the last of --tags and --no-tags counts (Git takes a shortened name too).
        about = [f for f in long if len(f) > 3 and '--tags'.startswith(f) or len(f) > 6 and '--no-tags'.startswith(f)]
        # An option that may take the next word as its value (`-vo --tags`, `--push-opt --tags`) leaves an ordinary push.
        plain = all(re.fullmatch(r'-[fuvqn46]+|-o.+', str(f)) or '=' in str(f) or str(f) in g._PUSH_VALUE or str(f) in about or str(f) in {
            '--follow-tags', '--no-follow-tags', '--signed', '--no-signed', '--no-recurse-submodules', '--force', '--verbose', '--quiet', '--progress', '--no-progress', '--no-verify', '--verify', '--porcelain',
            '--atomic', '--no-atomic', '--thin', '--no-thin', '--set-upstream', '--ipv4', '--ipv6'} for f in flags)
        tags_only = bool(about) and '--tags'.startswith(about[-1]) and not specs and plain
        how = ''
        for key, value in config.items():
            if re.fullmatch(r'remote\..+\.mirror', key) and ours(key) and value.casefold() not in {'false', 'no', 'off', '0'}:
                flags.append('--mirror')
            if re.fullmatch(r'remote\..+\.(?:push)?url', key) and ours(key):
                for place in value.split('\n'):
                    hit = re.match(r'(?:\.\.?[\\/]|[\\/]|[A-Za-z]:[\\/]|~|file://)', place) and self.write(
                        self.path(re.sub(r'^file://(?:/(?=[A-Za-z]:))?', '', place), repo), 'git push')
                    if hit:
                        return hit
        if protected and not specs:
            try:
                pairs = self.query(repo, 'config', '--get-regexp', r'^remote\..*\.mirror$').splitlines()
            except Exception:
                pairs = []
            # A push that names no remote is stopped when any remote is a mirror; `git push origin` names it.
            if any(ours(p.split(' ')[0]) and p.split(' ', 1)[-1].strip().casefold() not in {'false', 'no', 'off', '0'} for p in pairs if p.strip()):
                flags.append('--mirror')
        if not specs and not tags_only and protected:
            # Git adds up every configured refspec: the command's, the environment's and the repository's.
            found = [(k, v) for k, value in config.items() for v in value.split('\n')]
            found += [(c.env.get(f'GIT_CONFIG_KEY_{i}', '').casefold(), c.env.get(f'GIT_CONFIG_VALUE_{i}', '')) for i in range(8)]
            try:
                pairs = self.query(repo, 'config', '--get-regexp', r'^remote\..*\.push$').split()
                found += list(zip(pairs[::2], pairs[1::2]))
            except Exception:
                pass
            specs = [self.sh.word(v) for k, v in found if re.fullmatch(r'remote\..+\.push', k.casefold()) and ours(k) and v]
            # Whether a setting really applies depends on more than is read here (the spelling of the remote, the count
            # in the environment), so the current branch and push.default are checked as well.
            if specs:
                specs.append(self.sh.word('HEAD'))
            try:
                how = (config.get('push.default') or self.query(repo, 'config', '--get', 'push.default').strip()).casefold()
            except Exception:
                how = ''
        if protected and (how == 'matching' or any(str(s).lstrip('+') == ':' for s in specs)):
            return 'PROTECTED_BRANCH_PUSH', every
        now_on = self.switched.get(str(self.top(repo))) if self.switched else None
        if now_on and protected and not tags_only:
            bare = [s for s in specs if str(s).lstrip('+') in {'HEAD', '@'}] or not specs
            if bare and now_on.casefold() in {b.casefold() for b in protected}:
                return 'PROTECTED_BRANCH_PUSH', f'git push after switching to {now_on} would update that protected branch'
            # HEAD is the branch this command switched to, not the one the repository is on now.
            specs = [self.sh.word(now_on) if str(s).lstrip('+') in {'HEAD', '@'} else s for s in specs]
            if not specs:
                try:
                    follows = '' if how in {'current', 'simple', 'nothing'} else self.query(repo, 'rev-parse', '--abbrev-ref', '--symbolic-full-name', f'{now_on}@{{u}}').strip()
                except Exception:
                    follows = ''            # a new branch
                specs = [self.sh.word(now_on), *([self.sh.word(follows.split('/', 1)[1])] if '/' in follows else [])]
        if not specs and how == 'current':
            specs = [self.sh.word('HEAD')]          # not the branch it follows
        if protected:
            branch = g.lean_protected_push(repo, [*[f for f in flags if f not in g._PUSH_VALUE and str(f) not in (*about, *(('--follow-tags', '--no-follow-tags') if tags_only else ()))], *(['--tags'] if tags_only else []), positional[0] if positional else 'origin', *specs], protected)
            if branch:
                return 'PROTECTED_BRANCH_PUSH', (f'git push would update protected branch {branch}. Push a feature branch and open a '
                                                 'pull request; promotion is an operator action')
        remote = self.option(args, '--repo')
        remote = str(remote if remote is not None else positional[0] if positional else '')
        if re.match(r'(?:\.\.?[\\/]|[\\/]|[A-Za-z]:[\\/]|~|file://)', remote):
            hit = self.write(self.path(re.sub(r'^file://(?:/(?=[A-Za-z]:))?', '', remote), repo), 'git push')
            if hit:
                return hit
        forced = 'f' in short or 'd' in short or any(f in {'--mirror', '--delete', '--prune'} or (len(f) > 5 and '--force-with-lease'.startswith(f))
                                                     or f.startswith('--force') for f in long)
        forced = forced or any(str(s).startswith(('+', ':')) and str(s) != ':' for s in specs)
        if forced and not self.allowed('force_vcs'):
            return 'ACTION_FORCE_VCS', 'a forced push or remote branch deletion rewrites shared history and is not granted'
        return None

    # B3
    DUMP = re.compile(r'(?:\.dump|\.pgdump|\.bak|\.backup|\.mdf|\.ldf|\.bacpac|\.rdb)(?:\.(?:gz|zip|7z|xz|zst|bz2))?$|\.sql\.(?:gz|zip|7z|xz|zst|bz2)$'
                      r'|(?:^|[-_.])dump[-_.\w]*\.sql$|(?:^|/)pg_dumpall', re.I)
    KEYS = re.compile(r'(?:^|/)(?:id_(?:rsa|dsa|ecdsa|ed25519)|\.pgpass|\.netrc|\.git-credentials)$|\.(?:p12|pfx|jks|keystore|kdbx)$', re.I)
    PEM = re.compile(rb'-----BEGIN (?:[A-Z]+ )?PRIVATE KEY-----[\s\\nr"]+(?:[A-Za-z0-9+/=]{40,}[\s\\nr"]+){3,}')
    TOKENS = re.compile(rb'\bAKIA(?!IOSFODNN7EXAMPLE)[0-9A-Z]{16}\b|\bgh[pousr]_[A-Za-z0-9]{36,}\b|\bgithub_pat_[A-Za-z0-9_]{60,}\b'
                        rb'|\bsk_live_[A-Za-z0-9]{20,}\b|\bsk-ant-[A-Za-z0-9_-]{60,}|\bxox[abp]-[0-9]{8,}-[0-9A-Za-z-]{20,}')
    TOKEN_STARTS = (b'AKIA', b'ghp_', b'gho_', b'ghu_', b'ghs_', b'ghr_', b'github_pat_', b'sk_live_', b'sk-ant-', b'xoxa-', b'xoxb-', b'xoxp-')
    ENV_LINE = re.compile(rb'(?m)^[ \t]*(?:export[ \t]+)?[A-Za-z_][A-Za-z0-9_]*=[^\r\n]*\r?$')
    ENV_SECRET = re.compile(rb'(?mi)^[ \t]*(?:export[ \t]+)?[A-Z0-9_]*(?:PASSWORD|PASSWD|SECRET|API_?KEY|ACCESS_?KEY|TOKEN|PRIVATE_KEY|DATABASE_URL[A-Z_]*)'
                            rb'=[ \t]*["\']?(?!["\']?(?:$|\s|<|\$|\{|change|your|xxx|example|dummy|placeholder|fake|test|sample|todo|none|null|localhost))[^\s"\']{8,}')

    def secret_file(self, path, rel, head=None):
        """Why this file must not be published, judged by name and first bytes; else None."""
        g = self.g
        if g.secret_publish_name(rel) or self.DUMP.search(rel) or self.KEYS.search(rel):
            return 'its name marks a secret or a data dump'
        if head is None:
            try:
                if not stat.S_ISREG(os.lstat(path).st_mode):
                    return None
                with open(path, 'rb') as f:
                    head = f.read(262_144)
            except OSError:
                return None
        if head.startswith((b'PGDMP', b'SQLite format 3\0')):
            return 'it is a database file or dump'
        if re.search(rb'(?m)^--[ \t]*(?:PostgreSQL database(?: cluster)? dump|(?:MySQL|MariaDB) dump)', head[:4096]):
            return 'it is a database dump'
        # A plain search first: the patterns take 10 ms per file, and a build folder holds thousands.
        if b'PRIVATE KEY-----' in head and self.PEM.search(head) or any(x in head for x in self.TOKEN_STARTS) and self.TOKENS.search(head):
            return 'it holds a private key or live access token'
        name = rel.rsplit('/', 1)[-1].casefold()
        if name not in g.ENV_TEMPLATE_NAMES and not name.endswith(('.example', '.sample', '.template', '.md', '.py', '.ts', '.tsx', '.js')) and len(head) < 200_000:
            lines = [x for x in head.splitlines() if x.strip() and not x.lstrip().startswith(b'#')]
            if len(lines) >= 1 and len(self.ENV_LINE.findall(head)) >= 0.8 * len(lines) and self.ENV_SECRET.search(head):
                return 'it is an environment file with secret values'
        return None

    def staged(self, repo, sub, args, c):
        g = self.g
        blocked = lambda rel, why: ('SECRET_STAGE', (  # noqa: E731
            f'git {sub} would stage or commit {rel}: {why}. Secrets and data dumps are never published; add the file to '
            '.gitignore, or leave it out of the command'))
        try:
            if not self.in_repository(repo):
                return None         # no repository there: git itself will refuse
            if sub != 'update-index':
                args = self.listed_files(c, args, repo)
            if any(str(a).startswith((':/', ':(top)')) for a in args):
                root = self.top(repo).as_posix()
                args = [self.sh.word((root + '/' + re.sub(r'^:\(top\)|^:/', '', str(a))).rstrip('/')) if str(a).startswith((':/', ':(top)')) else a for a in args]
            if sub == 'update-index':
                names = [str(a).split(',')[-1] for a in args if not str(a).startswith('-')]
                if {'--stdin', '--index-info'} & set(map(str, args)):
                    listed = c.stdin or ''
                    for op, target in c.redirs:
                        path = self.path(target, c.base) if op == '<' and target is not None and not c.stdin else None
                        listed += path.read_text(encoding='utf-8', errors='replace') if path is not None and path.is_file() else ''
                    names += [n.split('\t')[-1].strip() for n in re.split(r'[\0\n]', listed) if self.sh.UNKNOWN not in n]
                rels = [n for n in names if '/' in n or '.' in n]
            else:
                _flags, named = g._split_git_args(args, g._ADD_VALUE) if sub != 'commit' else g._split_git_args(args, g._COMMIT_VALUE, 'mFCct')
                if any(self.sh.UNKNOWN in a for a in named):
                    # Unknown pathspecs: judge everything the command could reach.
                    keep = [a for a in args if str(a).startswith('-') and str(a) != '--']
                    if sub != 'commit':
                        args = [*keep, '-A']
                    else:
                        flags = {str(a) for a in keep}
                        args = [a for a in keep if str(a) not in {'-m', '-F', '--message', '--file'}] + (['-a'] if '-a' not in flags else [])
                rels = self.candidates(repo, sub, args)
            made = self.made_and_staged(repo, sub, args)
            if made:
                return blocked(*made)
            if not rels:
                return None
            top = Path(self.query(repo, 'rev-parse', '--show-toplevel').strip())
            blobs = self.blobs(top, [r[1] for r in rels if isinstance(r, tuple)])
        except Exception as exc:
            if 'is outside repository' in str(exc):
                return None         # git refuses the whole command
            return 'SECRET_STAGE', (f'cannot check what git {sub} would publish ({type(exc).__name__}). Retry; if it repeats, name the '
                                    'files explicitly')
        cache, budget = {}, [g.LINK_SCAN_CAP]

        def look(rel):
            rel, blob = rel if isinstance(rel, tuple) else (rel, None)
            g.remaining_timeout(1.0)
            return rel, self.secret_file(top / rel.rstrip('/'), rel, blobs.get(blob) if blob else None)
        try:
            if len(rels) > 200:         # reading many small files is mostly waiting
                from concurrent.futures import ThreadPoolExecutor      # slow to import, seldom needed
                with ThreadPoolExecutor(8) as pool:
                    looked = list(pool.map(look, rels, chunksize=64))
            else:
                looked = [look(rel) for rel in rels]
        except Exception as exc:
            return 'SECRET_STAGE', (f'{len(rels)} files are too many to check for secrets in the time this hook has ({type(exc).__name__}). '
                                    'Retry: files read once are read faster the second time')
        for rel, why in looked:
            path = top / rel.rstrip('/')
            if why:
                return blocked(rel, why)
            if g._pg_data_ancestor(path, top, cache):
                return blocked(rel, 'it is in a Postgres data folder')
            if rel.endswith('/'):
                found = g._secret_in_tree(path, budget)
                if found:
                    return blocked(rel, f'it holds {Path(found).name}')
        return None

    @staticmethod
    def all_tracked(flags):
        """git commit -a, also in -am"text"; what follows m, F, C, c, t, S or u is a value."""
        return any(str(f) == '--all' or (re.match(r'-[A-Za-z]', str(f)) and 'a' in re.split('[mFCctSu]', str(f)[1:], maxsplit=1)[0]) for f in flags)

    def made_and_staged(self, repo, sub, args):
        """(file, why) for a secret that an earlier part of this command writes and this part stages."""
        if sub not in {'add', 'stage', 'commit'} or not self.made:
            return None
        adds = sub != 'commit'
        flags, paths = self.g._split_git_args(args, self.g._ADD_VALUE) if adds else self.g._split_git_args(args, self.g._COMMIT_VALUE, 'mFCct')
        if self.dry(flags, sub) and adds:
            return None
        if not adds and not paths and not self.all_tracked(flags) and not any(str(f).startswith('--pathspec-from-file') for f in flags):
            return None
        tracked_only = not adds or any(str(f) in {'-u', '--update'} for f in flags)
        force = any(str(f) == '--force' or re.fullmatch(r'-[A-Za-z]*f[A-Za-z]*', str(f)) for f in flags)
        if any(str(f).startswith('--pathspec-from-file') for f in flags):
            paths = []
        # Without a path, -A, -u and commit -a cover the whole repository.
        specs = [self.path(re.sub(r'^:\([^)]*\)', '', str(p)), repo) for p in paths] if paths else [self.top(repo)]
        for path, source in self.made.items():
            rel = self.rel(path)
            if rel is None or not any(
                    (s is not None and self.inside(path, s)) or any(ch in str(p) for ch in '*?[') and fnmatch.fnmatch(path.name, re.split(r'[\\/]', str(p))[-1])
                    for s, p in zip(specs, paths or ['.'])):
                continue
            if isinstance(source, Path):
                why = self.secret_file(source, source.name) or self.secret_file(source, rel)
            else:
                why = self.secret_file(path, rel, (source or '').encode('utf-8', 'replace'))
            if not why:
                continue
            if tracked_only:
                try:
                    if not self.query(repo, 'ls-files', '--', str(path)).strip():
                        continue
                except Exception:
                    pass
            elif not force:
                try:
                    self.query(repo, 'check-ignore', '-q', '--', str(path))
                    continue            # ignored, so git leaves it out
                except Exception:
                    pass
            return rel, why
        return None

    def blobs(self, top, shas):
        """{object id: its first bytes} from one `git cat-file`."""
        if not shas:
            return {}
        out = {}
        proc = subprocess.Popen(['git', '--no-optional-locks', '-C', str(top), 'cat-file', '--batch'], stdin=subprocess.PIPE,
                                stdout=subprocess.PIPE, stderr=subprocess.DEVNULL)
        try:
            for sha in dict.fromkeys(shas):
                self.g.remaining_timeout(1.0)
                proc.stdin.write(sha.encode() + b'\n')
                proc.stdin.flush()
                header = proc.stdout.readline().split()
                if len(header) != 3:
                    raise RuntimeError('a staged object cannot be read')
                size = int(header[2])
                out[sha] = proc.stdout.read(min(size, 262_144))
                left = size - len(out[sha]) + 1
                while left > 0:
                    got = proc.stdout.read(min(left, 1 << 20))
                    if not got:
                        break
                    left -= len(got)
        finally:
            proc.kill()
            proc.wait()
        return out

    @staticmethod
    def present(raw):
        """Paths of `git status --porcelain -z` that still exist after the command (deletions publish nothing)."""
        return [x[3:] for x in raw.split('\0') if len(x) > 3 and x[1] != 'D' and not (x[0] == 'D' and x[1] == ' ')]

    def listed_files(self, c, args, repo):
        """The arguments with the names from --pathspec-from-file in its place, when its text is known."""
        named = self.option(args, '--pathspec-from-file')
        if named is None:
            return args
        text = c.stdin
        if str(named) != '-' or text is None:
            source = named if str(named) != '-' else next((t for op, t in c.redirs if op == '<' and t is not None), None)
            base = repo if str(named) != '-' else c.base            # Git looks for it in the folder of `git -C`
            path = self.path(source, base) if source is not None else None
            try:
                text = self.written_text(self.sh._file_key(source, base, c.dialect)) or path.read_text(encoding='utf-8') if path is not None else None
            except (OSError, ValueError):
                text = None
        names = [n.strip('\r') for n in re.split(r'[\0\n]', text or '') if n.strip()]
        if not names or len(names) > 2000 or sum(len(n) for n in names if self.EXCLUDED.match(n)) > 8000 or any(
                self.sh.UNKNOWN in n or n.startswith(('"', '-')) or n.startswith(':') and not n.startswith((':/', ':(top)', ':(literal)')) and not self.EXCLUDED.match(n) for n in names):
            return args             # not known: everything is checked
        keep, skip = [], False
        for a in args:
            if skip or str(a).startswith('--pathspec-f'):
                skip = not skip and str(a) == '--pathspec-from-file'
                continue
            keep.append(a)
        return [*keep, *([] if '--' in map(str, keep) else [self.sh.word('--')]), *map(self.sh.word, names)]

    def in_repository(self, repo):
        try:
            return Path(repo).is_dir() and any((p / '.git').exists() for p in (Path(repo), *Path(repo).parents))
        except OSError:
            return True

    EXCLUDED = re.compile(r':(?:[!^]|\([^)]*exclude)')

    def status_of(self, repo, query, paths):
        """Changed files under these paths, asked in parts: one Windows command holds 32,000 characters."""
        paths = [str(p) for p in paths]
        without = [p for p in paths if self.EXCLUDED.match(p)]        # these limit every part
        out, part, size = [], [], 0
        for path in [*(p for p in paths if p not in without), None]:
            if part and (path is None or size + len(path) > 8000):
                out += self.present(self.query(repo, *query, '--', *part, *without))
                part, size = [], 0
            if path is not None:
                part.append(path)
                size += len(path) + 3
        return out if len(without) < len(paths) else self.present(self.query(repo, *query, '--', *without))

    def candidates(self, repo, sub, args):
        g = self.g
        if sub in {'add', 'stage'}:
            flags, paths = g._split_git_args(args, g._ADD_VALUE)
            if self.dry(flags, sub):
                return []
            listed = any(str(f).startswith('--pathspec-from-file') for f in flags)
            broad = listed or any(str(f) in {'-A', '--all', '-u', '--update', '-p', '--patch', '-i', '--interactive', '-e', '--edit'} or re.fullmatch(r'-[a-z]*[Au][a-z]*', str(f)) for f in flags)
            if not paths and not broad:
                return []
            force = any(str(f) == '--force' or re.fullmatch(r'-[A-Za-z]*f[A-Za-z]*', str(f)) for f in flags)
            tracked = any(str(f) in {'-u', '--update'} for f in flags)
            query = ['status', '--porcelain=v1', '-z', '--no-renames', '--untracked-files=' + ('no' if tracked else 'all')]
            if force:
                query.append('--ignored=traditional')
            if not paths or listed:
                return self.present(self.query(repo, *query))
            return self.status_of(repo, query, paths)
        flags, paths = g._split_git_args(args, g._COMMIT_VALUE, 'mFCct')
        out = []
        if not paths or any(str(f) in {'-i', '--include'} for f in flags):      # `commit -- path` leaves the rest of the index out
            raw = self.query(repo, 'diff', '--cached', '--raw', '--no-abbrev', '-z', '--no-renames', '--diff-filter=d').split('\0')
            index = {name: head.split()[3] for head, name in zip(raw[::2], raw[1::2]) if head.split()[1:2] != ['160000']}
            # What is committed is the staged text, which the file on disk need not have any more.
            moved = set(self.query(repo, 'diff', '--name-only', '-z', '--no-renames').split('\0')) if index else set()
            out = [(name, sha) if name in moved else name for name, sha in index.items()]
        if self.all_tracked(flags) or any(str(f).startswith('--pathspec-from-file') for f in flags):
            out += [p for p in self.query(repo, 'diff', '--name-only', '-z', '--no-renames', '--diff-filter=d').split('\0') if p]
        if paths:
            out += self.status_of(repo, ['status', '--porcelain=v1', '-z', '--no-renames', '--untracked-files=no'], paths)
        return out

    # ---- file deletion: B2, B5, B6 ----

    def linked(self, target, status, detail):
        _ok, code, message, _extra = self.g._linked_tree_denial(target, status, detail)
        return code, message

    REMOVERS = frozenset({'rm', 'remove-item', 'ri', 'del', 'erase', 'rd', 'rmdir', 'rimraf', 'unlink', 'shred', 'srm', 'trash', 'del-cli'})

    def deletes(self, c, prog):
        words = c.words
        if prog in {'npx', 'pnpx', 'bunx', 'pnpm', 'yarn', 'npm', 'bun'}:
            at = next((i for i, w in enumerate(words[1:], 1) if not w.startswith('-') and w not in {'exec', 'x', 'dlx', 'run'}
                       and words[i - 1] not in {'-p', '--package', '-C', '--prefix', '--dir', '--filter', '-w', '--workspace', '-F'}), None)
            if at is None or self.sh.program(words[at]) not in {'rimraf', 'del-cli', 'shx'}:
                return None
            words = words[at:]
            if self.sh.program(words[0]) == 'shx':
                words = words[1:]
            prog = self.sh.program(words[0]) if words else ''
        if prog == 'robocopy' and any(w.casefold() == '/l' for w in words):
            return None             # it only lists
        if prog == 'robocopy' and any(w.casefold() in {'/mir', '/purge'} for w in words):
            rest = [w for w in words[1:] if not w.startswith('/')]
            if len(rest) > 1:
                return self.delete_word(rest[1], c, True, 'robocopy /MIR')
            return None
        if prog == 'rsync' and any(str(w).startswith('--delete') for w in words):
            rest = [w for w in words[1:] if not w.startswith('-')]
            if any(str(w) == '--dry-run' or re.fullmatch(r'-[A-Za-z]*n[A-Za-z]*', w) for w in words[1:]):
                return None
            return self.delete_word(rest[-1], c, True, 'rsync --delete') if len(rest) > 1 else None
        if prog in {'clear-content', 'clc', 'truncate'}:
            named = [w for w in words[1:] if not w.startswith('-')]
            return self.each(c, named or self.sh._listed_paths(c.producers), prog)
        if prog in {'format', 'mkfs', 'diskpart', 'format-volume', 'clear-disk'} and len(words) > 1:
            return 'ACTION_DESTRUCTIVE_DATA', f'{prog} erases a disk and is not granted'
        if prog not in self.REMOVERS:
            return None
        ps_style = c.dialect == 'ps' and prog != 'rimraf'
        args = words[1:]
        recursive = prog == 'rimraf' or any(
            re.fullmatch(r'-[A-Za-z]*[rR][A-Za-z]*', w) and len(w) < 7 or w == '--recursive' or w.casefold() == '/s'
            or re.fullmatch(r'-rec(?:u(?:r(?:se?)?)?)?(?::\$?true)?', w, re.I) for w in args)
        if ps_style:
            named = self.sh.ps_value(c, '-path', '-literalpath')
            targets = (self.sh.ps_list(words, named) if named is not None else []) + self.sh.ps_positional(c)
            if any(re.fullmatch(r'(?i)-(?:wh\w*|wi)(?::\$?true)?', w) for w in args):
                return None
        else:
            targets, after = [], False
            for w in args:
                if after:
                    targets.append(w)
                elif w == '--':
                    after = True
                elif not w.startswith('-') and not (prog in {'rd', 'rmdir', 'del', 'erase'} and re.fullmatch(r'/[A-Za-z](?::.*)?', w)):
                    targets.append(w)
        if prog == 'rmdir' and not recursive:
            return None if c.dialect != 'ps' else self.each_delete(c, targets, False, prog)
        if not targets and c.piped:
            targets = self.sh._listed_paths(c.producers) or [self.sh.word(self.sh.UNKNOWN)]
            wide = any(p.prog in {'get-childitem', 'gci', 'ls', 'dir', 'find'} and any(
                re.match(r'-rec', w, re.I) or p.prog == 'find' for w in p.words) for p in c.producers if hasattr(p, 'words'))
            recursive = recursive or wide
        return self.each_delete(c, targets, recursive, prog)

    def each_delete(self, c, targets, recursive, what):
        for t in targets:
            hit = self.delete_word(t, c, recursive, what)
            if hit:
                return hit
        return None

    def delete_word(self, target, c, recursive, what):
        emptied = re.fullmatch(r'(.*[^\\/*])[\\/]\*{1,2}', str(target), re.S) if recursive else None
        if emptied:             # `rm -rf src/*` deletes what is in src
            for path in self.paths(self.sh.word(emptied.group(1)), c.base):
                hit = self.delete(path, True, what) if path is not None else None
                if hit:
                    return hit
        for path in self.paths(target, c.base):
            if path is None:
                if recursive:
                    return self.linked(re.sub(self.sh.UNKNOWN, '<unknown>', str(target)), 'error', 'the target cannot be shown before the command runs')
                self.note('FOREIGN_PATH', f'{what}: the target cannot be shown before the command runs')
                continue
            if path.name.startswith('\x02'):
                continue
            hit = self.delete(path, recursive, what, whole=str(target).rstrip('/\\') in {'*', './*', '.*'} or '/**' in str(target))
            if hit:
                return hit
        return None

    BUILD = frozenset('''node_modules __pycache__ .pytest_cache .mypy_cache .ruff_cache .turbo .cache coverage htmlcov dist build out
.next .nuxt .svelte-kit .parcel-cache .vite .tmp tmp temp .tox .nox target playwright-report test-results storybook-static'''.split())

    def delete(self, path, recursive, what, whole=False):
        """One resolved path that would be deleted."""
        rel = self.rel(path)
        if rel is None:
            for root in self.roots:
                if self.inside(root, path):
                    return 'ACTION_DESTRUCTIVE_DATA', f'{what} would delete a folder that holds the project'
            if self.in_temp(path) and not any(os.path.normcase(str(path)) == os.path.normcase(str(t)) for t in self.temp):
                self.note('FOREIGN_PATH', f'{what} deletes in the temp folder')
                return None
            return 'FOREIGN_PATH', f'{what} would delete outside the project folders: {self.show(path)}'
        if self.governed(rel):
            return self.control(rel, what)
        parts = [p.casefold() for p in rel.split('/')]
        if '.git' in parts and rel != '.git/index.lock':
            return 'ACTION_DESTRUCTIVE_DATA', f'{what} would delete Git data ({rel})'
        if not recursive:
            return None
        if rel in {'.', ''} or self.holds_governed(rel):
            return 'ACTION_DESTRUCTIVE_DATA', f'{what} would delete the project or its guard ({rel})'
        status, detail = self.g.linked_tree_scan(path)
        if status == 'linked' or (status == 'error' and not self.generated(path)):
            return self.linked(path, status, detail)
        if self.g._is_worktrees_root(path) and not self.allowed('destructive_data'):
            return 'ACTION_DESTRUCTIVE_DATA', f'recursive delete of worktree root {rel} needs destructive_data; use git worktree remove'
        if self.allowed('destructive_data') or not path.is_dir():
            return None
        try:
            tracked = self.query(path, 'ls-files', '-z', '--', '.')
        except Exception as exc:
            # No repository: nothing is tracked. Any other failure leaves the question open.
            if self.generated(path) or 'exited 128' in str(exc) and not self.in_repository(path):
                tracked = ''
            else:
                return 'ACTION_DESTRUCTIVE_DATA', (f'{what} would delete {rel}, and Git did not answer whether it holds files under version '
                                                   f'control ({type(exc).__name__}). Retry')
        if tracked.strip('\0'):
            return 'ACTION_DESTRUCTIVE_DATA', (f'{what} would delete {rel}, a folder with files under version control. Use git rm -r (it keeps '
                                               'them recoverable), or delete the single files')
        if (path / '.git').exists():
            return 'ACTION_DESTRUCTIVE_DATA', f'{what} would delete {rel}, a Git checkout; use git worktree remove'
        return None

    def generated(self, path):
        rel = self.rel(path)        # names above the project say nothing about it
        return rel is not None and any(p.casefold() in self.BUILD for p in rel.split('/'))

    def inside(self, inner, outer):
        a, b = os.path.normcase(str(inner)), os.path.normcase(str(outer)).rstrip('\\/')
        return a == b or a.startswith(b + os.sep)

    # ---- writes through programs: B5, B6 ----

    READERS = None

    def wrote(self, c, targets, body):
        """What this command puts in a file, for a later `git add` of it."""
        for t in targets:
            path = self.path(t, c.base) if t is not None else None
            if path in self.made and body:
                self.made[path] = str(body)

    def items_piped(self, c):
        last = next((p for p in reversed(c.producers) if isinstance(p, self.sh.Command)), None)
        return last is not None and last.prog in {'get-item', 'gi', 'get-childitem', 'gci', 'ls', 'dir'}

    def each(self, c, targets, what):
        for t in targets:
            if t is None or self.sh.is_null(t):
                continue
            for path in self.paths(t, c.base):
                if path is not None and path.name.startswith('\x02'):
                    path = path.parent
                hit = self.write(path, what)
                if hit:
                    return hit
        return None

    LAST_VALUES = {'install': {'-m', '--mode', '-o', '-g', '--owner', '--group'}, 'rsync': {'-e', '--rsh', '--exclude', '--include', '-f', '--filter'},
                   'scp': {'-i', '-P', '-o', '-F', '-l', '-c', '-J', '-D'}}
    LAST = frozenset({'cp', 'install', 'ln', 'xcopy', 'robocopy', 'rsync', 'scp', 'copy', 'move', 'mklink', 'ditto'})
    ALL = frozenset({'touch', 'mkdir', 'md', 'tee', 'tee-object', 'chmod', 'chown', 'attrib', 'icacls', 'takeown', 'mkfifo', 'setfacl', 'ed', 'ex',
                     'vi', 'vim', 'nano', 'notepad', 'code', 'dos2unix', 'unix2dos'})
    PS_WRITERS = frozenset({'set-content', 'sc', 'add-content', 'ac', 'out-file', 'new-item', 'ni', 'set-item', 'rename-item', 'rni', 'ren',
                            'export-csv', 'export-clixml', 'set-acl', 'set-itemproperty', 'unblock-file', 'start-transcript', 'mkdir', 'md'})
    PS_COPY = frozenset({'copy-item', 'cpi', 'cp', 'copy', 'move-item', 'mi', 'mv', 'move'})
    # program -> (options naming an output file or folder)
    DUMPS = frozenset({'pg_dump', 'pg_dumpall', 'mysqldump'})
    OUTPUTS = {
        'curl': ('-o', '--output', '--output-dir', '-D', '--dump-header', '-c', '--cookie-jar', '--trace'), 'wget': ('-O', '--output-document', '-P', '--directory-prefix', '-o'),
        'invoke-webrequest': ('-outfile',), 'iwr': ('-outfile',), 'invoke-restmethod': ('-outfile',), 'irm': ('-outfile',),
        'pg_dump': ('-f', '--file'), 'pg_dumpall': ('-f', '--file'), 'mysqldump': ('-r', '--result-file'), 'psql': ('-o', '--output', '-L', '--log-file'),
        'unzip': ('-d',), **dict.fromkeys(('gcc', 'g++', 'cc', 'c++', 'clang', 'clang++', 'rustc', 'go', 'csc'), ('-o',)),
        'tsc': ('--outDir', '--outFile', '--declarationDir'), 'dotnet': ('-o', '--output'), 'esbuild': ('--outfile', '--outdir'), 'vite': ('--outDir',),
         'sort': ('-o', '--output'), 'jq': (), 'pandoc': ('-o', '--output'), 'ffmpeg': (),
        'expand-archive': ('-destinationpath',), 'compress-archive': ('-destinationpath',), 'export-csv': ('-path',), 'certutil': (),
        'bitsadmin': (), 'start-bitstransfer': ('-destination',), 'openssl': ('-out',), 'ssh-keygen': ('-f',), 'split': (),
        'tree': ('-o',), 'base64': ('-o', '--output'), 'less': ('-o', '-O', '--log-file'),
    }
    # package manager -> options naming the folder it installs into
    INSTALLS = {'npm': ('--prefix', '-C'), 'pnpm': ('--dir', '-C', '--prefix'), 'yarn': ('--cwd',), 'bun': ('--cwd',),
                'pip': ('--target', '-t', '--prefix', '--root', '--src'), 'pip3': ('--target', '-t', '--prefix', '--root', '--src')}

    def writes(self, c, prog):
        words, args = c.words, c.words[1:]
        ps = c.dialect == 'ps'
        if ps and prog in self.PS_COPY:
            dest = self.sh.ps_value(c, '-destination')
            source = self.sh.ps_value(c, '-path', '-literalpath')
            rest = self.sh.ps_positional(c)
            if source is None and rest:
                source = rest[0]
                rest = rest[len(self.sh.ps_list(words, source)):]
            if dest is None and rest:
                dest = rest.pop(0)
            return self.copied(c, self.sh.ps_list(words, source) if source is not None else self.sh._listed_paths(c.producers), dest, prog,
                               prog in {'move-item', 'mi', 'mv', 'move'})
        if ps and prog in self.PS_WRITERS or prog in {'set-content', 'add-content', 'out-file', 'new-item'}:
            targets = [self.sh.ps_value(c, '-path', '-literalpath', '-filepath')]
            rest = self.sh.ps_positional(c)
            if targets == [None]:
                targets = rest[:1]
            if targets:
                targets = self.sh.ps_list(words, targets[0])
            if self.items_piped(c) and self.sh.ps_value(c, '-path', '-literalpath', '-filepath') is None and (
                    prog in {'rename-item', 'rni', 'ren'} or not targets and prog not in {'out-file', 'new-item', 'ni', 'mkdir', 'md'}):
                targets = self.sh._listed_paths(c.producers)        # Get-Item x | Set-Content -Value y
            if prog in {'new-item', 'ni'}:
                name = self.sh.ps_value(c, '-name')
                if name is not None:
                    targets = [self.sh.word(str(targets[0] if targets else '.') + '/' + name)]
                linked = self.sh.ps_value(c, '-target', '-value')
                kind = str(self.sh.ps_value(c, '-itemtype', '-type') or '').casefold()
                if linked is not None and kind in {'hardlink', 'symboliclink', 'junction'}:
                    hit = self.link_source(c, linked, prog)
                    if hit:
                        return hit
            if any(re.match(r'(?i)(?:hk|registry|env|variable|function|alias|cert)\w*:', str(t or '')) for t in targets):
                return None
            if prog in {'rename-item', 'rni', 'ren'} and targets:       # the new name is in the same folder
                name = self.sh.ps_value(c, '-newname') or next(iter(rest[1:] if targets[0] in rest[:1] else rest[:1]), None)
                if name is not None:
                    return self.copied(c, targets, self.sh.word((re.sub(r'[^\\/]+[\\/]*$', '', str(targets[0])) or './') + str(name)), prog, True)
            hit = self.each(c, targets, prog)
            if not hit and prog in {'set-content', 'sc', 'add-content', 'ac', 'out-file', 'new-item', 'ni'}:
                body = self.sh.ps_value(c, '-value', '-inputobject')
                body = body if body is not None else rest[-1] if len(rest) > 1 else c.stdin
                self.wrote(c, targets, body)
            return hit
        if prog == 'mv':
            rest = self.no_options(args, {'-t', '--target-directory', '-S'})
            dest = self.option(args, '-t', '--target-directory')
            if dest is None and len(rest) > 1:
                dest = rest.pop()
            return self.copied(c, rest, dest, prog, True)
        if prog == 'robocopy' and any(w.casefold() == '/l' for w in args):
            return None
        if prog in self.LAST:
            rest = self.no_options(args, {'-t', '--target-directory', '-S', '--suffix'} | self.LAST_VALUES.get(prog, set()))
            rest = [w for w in rest if not (c.dialect == 'cmd' or prog in {'xcopy', 'robocopy', 'copy', 'move'}) or not re.fullmatch(r'/[A-Za-z]{1,6}(?::\S*)?', w)]
            dest = self.option(args, '-t', '--target-directory')
            if prog == 'mklink':
                hit = self.link_source(c, rest[1], prog) if len(rest) > 1 else None
                return hit or self.each(c, rest[:1], prog)
            if prog == 'robocopy':
                return self.copied(c, rest[:1], rest[1] if len(rest) > 1 else None, prog, any(w.casefold() in {'/move', '/mov'} for w in args))
            if prog == 'install' and '-d' in args:
                return self.each(c, rest, prog)
            if dest is None and len(rest) > 1:
                dest = rest.pop()
            if prog == 'ln':
                for source in rest:
                    hit = self.link_source(c, source, prog)
                    if hit:
                        return hit
            if prog in {'scp', 'rsync'} and dest is not None and re.match(r'^(?:[\w.-]+@)?[\w.-]{2,}:', dest):
                return None
            return self.copied(c, rest, dest, prog, prog == 'move')
        if prog in self.ALL or (prog in {'mkdir', 'md'}):
            skip = {'-m', '--mode', '-r', '-t', '-d', '--reference', '--date'} if prog in {'touch', 'mkdir', 'md'} else set()
            rest = self.no_options(args, skip)
            if prog in {'chmod', 'chown', 'setfacl'}:
                rest = rest[1:]
            if prog in {'tee', 'tee-object'} and c.stdin:
                hit = self.each(c, rest, prog)
                self.wrote(c, rest, c.stdin)
                if hit:
                    return hit
            if prog in {'attrib', 'icacls', 'takeown'}:
                rest = [w for w in rest if not w.startswith(('+', '/')) and re.search(r'[\\/.]', w)][:1]
            if prog == 'tee-object':
                rest = [self.sh.ps_value(c, '-filepath', '-literalpath')] if self.sh.ps_value(c, '-filepath', '-literalpath') is not None else rest[:1]
            return self.each(c, rest, prog)
        if prog in {'sed', 'perl', 'ruby', 'gsed'}:
            inplace = any(re.fullmatch(r'-[A-Za-z]*i.*', w) and not w.startswith('--') and (prog != 'sed' or re.match(r'-[nErsuz]*i', w)) or w.startswith('--in-place') for w in args)
            files = self.no_options(args, {'-e', '-f', '--expression', '--file', '-E'} if prog != 'sed' and prog != 'gsed' else {'-e', '-f', '--expression', '--file'})
            if inplace:
                scripted = any(re.match(r'-\w*[ef]$|--expression|--file', w) for w in args)
                return self.each(c, files if scripted or prog in {'perl', 'ruby'} else files[1:], f'{prog} -i')
            if prog == 'sed':
                for w in args:
                    for m in re.finditer(r'(?:^|[;}/\d$])\s*w\s+([^\s;}]+)', w):
                        hit = self.each(c, [self.sh.word(m.group(1))], 'sed w')
                        if hit:
                            return hit
            return None
        if prog in {'awk', 'gawk', 'mawk'}:
            text = ' '.join(args)
            targets = [self.sh.word(m.group(1)) for m in re.finditer(r'>>?\s*"([^"]+)"', text)]
            if any(re.fullmatch(r'inplace', w) for w in args):
                targets += self.no_options(args, {'-i', '-v', '-F', '-f'})[1:]
            hit = self.each(c, targets, prog)
            if hit:
                return hit
            for m in re.finditer(r'(?:system\(\s*"((?:[^"\\]|\\.)*)"|\|\s*"([^"]+)")', text):
                hit = self.items(self.sh.read_commands((m.group(1) or m.group(2)).replace('\\"', '"'), 'bash', c.base))
                if hit:
                    return hit
            return None
        if prog == 'dd':
            return self.each(c, [self.sh.word(w[3:]) for w in args if w.startswith('of=')], prog)
        if prog in {'tar', 'bsdtar'}:
            text = ''.join(str(w).lstrip('-') for w in args[:1])
            where = self.option(args, '-C', '--directory')
            file = self.option(args, '-f', '--file') or (args[1] if len(args) > 1 and 'f' in text else None)
            if 'x' in text or '--extract' in args:
                return self.each(c, [where if where is not None else self.sh.word('.')], 'tar')
            if any(x in text for x in 'cru') or '--create' in args:
                return self.each(c, [file], 'tar') if file is not None else None
            return None
        if prog in {'7z', '7za'} and args[:1] and args[0] in {'x', 'e'}:
            return self.each(c, [self.sh.word(w[2:]) for w in args if w.startswith('-o')] or [self.sh.word('.')], prog)
        if prog == 'patch':
            hit = self.patch(c, [w for w in args if not w.startswith('-')], c.base, 'patch')
            return hit or self.each(c, self.no_options(args, {'-i', '-p', '-d', '-o'})[:1], prog)
        if prog == 'venv' or prog == 'virtualenv':
            return self.each(c, self.no_options(args, {'-p', '--python', '--prompt'}), prog)
        if prog == 'unzip':
            where = self.option(args, '-d')
            return self.each(c, [where], prog) if where is not None else None
        if prog in {'setx', 'reg', 'sc', 'schtasks', 'crontab', 'systemctl'}:
            self.note('FOREIGN_PATH', f'{prog} changes machine settings')
            return None
        if prog == 'json' and re.search(r'\bjson\.tool\b', c.text):
            return self.each(c, self.no_options(args, {'--indent'})[1:2], 'python -m json.tool')
        if prog == 'uniq':
            return self.each(c, self.no_options(args, {'-f', '-s', '-w'})[1:2], prog)
        if prog in self.INSTALLS and '--dry-run' not in args and any(w in {'install', 'i', 'ci', 'add', 'update', 'uninstall', 'remove', 'link'} for w in args):
            return self.each(c, [self.option(args, n) for n in self.INSTALLS[prog]], f'{prog} install')
        if prog in {'npx', 'bunx', 'pnpx', 'npm', 'pnpm', 'yarn', 'bun'}:
            at = next((i for i, w in enumerate(args) if not w.startswith('-') and w not in {'exec', 'x', 'dlx'}), None)
            if at is not None and self.sh.program(args[at]) in {'tsc', 'esbuild', 'vite', 'prettier', 'eslint', 'stylelint', 'biome'}:
                prog, args = self.sh.program(args[at]), args[at + 1:]
        if prog in {'compress-archive', 'expand-archive'} and self.sh.ps_value(c, '-destinationpath') is None:
            named = self.sh.ps_positional(c)
            return self.each(c, named[-1:] if len(named) > 1 or self.sh.ps_value(c, '-path', '-literalpath') is not None else [self.sh.word('.')], prog)
        if prog == 'tsc' and {'--noEmit', '--showConfig', '--version', '--help', '--listFilesOnly'} & {str(w) for w in args}:
            return None
        low = {str(w) for w in args}
        if (prog == 'prettier' and low & {'--write', '-w'}) or (prog in {'eslint', 'stylelint', 'biome'} and low & {'--fix', '--write'}) or (
                prog == 'ruff' and (low & {'--fix', '--fix-only'} or args[:1] == ['format'])) or prog in {'black', 'isort', 'autopep8'}:
            if not low & {'--check', '--check-only', '--diff', '--list-different', '-l', '--version', '--help'}:
                hit = self.each(c, [w for w in self.no_options(args, {'-c', '--config', '--rule', '--select', '--ignore', '--ext', '--parser'})
                                    if re.search(r'[\\/]', w)], prog)
                if hit:
                    return hit
        names = self.OUTPUTS.get(prog)
        if names is not None:
            hit = self.each(c, [self.option(args, n) for n in names], prog)
            if prog in self.DUMPS:
                for named in filter(None, (self.option(args, n) for n in names)):
                    self.made[self.path(named, c.base)] = 'PGDMP'
            return hit or self.unknown_program(c, prog)
        return self.unknown_program(c, prog)

    def copied(self, c, sources, dest, what, moves):
        if dest is not None:
            for path in self.paths(dest, c.base):
                hit = self.write(path, what)
                if hit:
                    return hit
                rel = self.rel(path) if path is not None else None
                if rel is None:
                    continue
                for source in sources:
                    if source is None:
                        continue
                    name = re.split(r'[\\/]', str(source).rstrip('/\\'))[-1]
                    folder = '' if rel == '.' else rel.rstrip('/') + '/'
                    self.made[path / name if path.is_dir() else path] = self.path(source, c.base)
                    for candidate in ([folder + name] if path.is_dir() or str(dest).endswith(('/', '\\')) else []):
                        if self.governed(candidate):
                            return self.control(candidate, what)
                        if str(source).rstrip('/').endswith('/.'):       # what is in the folder lands here
                            inside = self.path(source, c.base)
                            try:
                                named = sorted(p.name for p in inside.iterdir())
                            except (OSError, AttributeError):
                                named = ['.cursor'] if rel == '.' else []
                            hit = next((n for n in named if n in {'.cursor', '.eif', '.claude'} or self.governed(folder + n)), None)
                            if hit:
                                return self.control(folder + hit, what)
                        elif name in {'.cursor', '.eif', '.claude'}:
                            return self.control(candidate, what)
                    if self.holds_governed(rel) and rel != '.' and path.is_dir() and any(ch in str(source) for ch in '*?'):
                        return self.control(rel, what)
        if moves:
            for source in sources:
                if source is None:
                    continue
                for path in self.paths(source, c.base):
                    if path is None or path.name.startswith('\x02'):
                        continue
                    rel = self.rel(path)
                    if rel is None:
                        if self.in_temp(path):
                            continue
                        return 'FOREIGN_PATH', f'{what} would move a file from outside the project folders: {self.show(path)}'
                    if self.governed(rel) or self.holds_governed(rel):
                        return self.control(rel, what)
                    if '.git' in [p.casefold() for p in rel.split('/')]:
                        return 'ACTION_DESTRUCTIVE_DATA', f'{what} would move Git data ({rel})'
        return None

    def link_source(self, c, source, what):
        path = self.path(source, c.base)
        rel = self.rel(path) if path is not None else None
        if rel is not None and (self.governed(rel) or (self.holds_governed(rel) and rel != '.')):
            return self.control(rel, f'{what} (a second name for it)')
        return None

    def option(self, args, *names):
        for i, w in enumerate(args):
            low = str(w)
            for n in names:
                if low == n or (n.startswith('-') and len(n) > 2 and not n.startswith('--') and low.casefold() == n):
                    return args[i + 1] if i + 1 < len(args) else None
                if n.startswith('--') and low.startswith(n + '='):
                    return self.sh.word(low.split('=', 1)[1])
                if len(n) == 2 and n[0] == '-' and low.startswith(n) and len(low) > 2 and not low.startswith('--'):
                    return self.sh.word(low[2:])
                if len(n) == 2 and n[1] in 'oOfC' and re.fullmatch(r'-[A-Za-z]+' + n[1], low):
                    return args[i + 1] if i + 1 < len(args) else None
        return None

    def no_options(self, args, takes=frozenset()):
        out, i, after = [], 0, False
        while i < len(args):
            w = args[i]
            if after:
                out.append(w)
            elif w == '--':
                after = True
            elif w.startswith('-') and w != '-' and not (getattr(w, 'lit', False) and ' ' in w):
                if str(w) in takes:
                    i += 1
            else:
                out.append(w)
            i += 1
        return out

    SAFE_ON_GUARD = frozenset('''json http py_compile compileall ast tokenize pip timeit cprofile cd set-location pushd popd echo printf write-output write-host export set-env set test [ [[ true false exit return read
pytest unittest coverage tox nox gh start-process xargs find for get-acl which where type command source . sudo ssh gpg less open wait
sleep kill ps jobs basename dirname realpath readlink stat cygpath sh bash zsh dash powershell pwsh cmd python python3 py node wsl eval iex
invoke-expression foreach-object where-object select-object sort-object measure-object format-table format-list out-string out-null
convertfrom-json convertto-json get-content select-string compare-object get-filehash get-item get-childitem test-path resolve-path
split-path join-path ruff mypy flake8 pylint tsc eslint cspell yamllint shellcheck bandit cloc wc sha1sum sha224sum sha256sum sha384sum sha512sum b2sum cksum md5sum diff cmp file jq yq
rg grep egrep fgrep cat head tail nl awk cut sort uniq tr du df ls tree bat hexdump xxd strings od comm join paste fold column expand
base64 7z zip tar gzip gunzip zcat curl wget'''.split())

    # A reader that is told to run a program on what it reads is that program.
    RUNS_A_PROGRAM = {'rg': ('--pre', '--hostname-bin'), 'sort': ('--compress-program',),
                      'tar': ('--to-command', '--use-compress-program', '-I', '--checkpoint-action')}

    def unknown_program(self, c, prog):
        """A program this module does not know, handed one of the guard's files."""
        if prog == 'git':
            return None             # self.git judged it
        runs = any(str(w).split('=', 1)[0] in self.RUNS_A_PROGRAM.get(prog, ()) for w in c.words[1:])
        if not runs and {'--check', '--list-different', '--dry-run', '--diff'} & {str(w) for w in c.words[1:]}:
            return None
        if re.fullmatch(r'(?:get|test|measure|select|compare|format|show|resolve|find|read)-\w+', prog):
            return None             # PowerShell verbs that only read
        if not runs and (prog in self.SAFE_ON_GUARD or self.sh.PYTHONS.match(prog) or prog in self.g.LEAN_READ_ONLY_PROGRAMS):
            if self.sh.PYTHONS.match(prog) or prog in self.sh.NODES:
                return self.script_on_guard(c, prog)
            if prog in {'ruff', 'eslint', 'sort', 'yq', 'xxd'} and not any(
                    str(w) in {'--fix', 'format', '-i', '-o', '--in-place', '--fix-only'} or str(w) == '-r' and prog == 'xxd' for w in c.words):
                return None
            if prog in {'gzip', 'gunzip'} and any(re.fullmatch(r'-[a-z0-9]*[clt][a-z0-9]*|--(?:stdout|to-stdout|list|test)', str(w)) for w in c.words[1:]):
                return None         # to the screen; the file stays
            if prog not in {'ruff', 'eslint', 'gzip', 'gunzip', 'sort', 'yq', 'xxd'}:
                return None
        for w in c.words[1:]:
            text = str(w).split('=', 1)[-1] if str(w).startswith('-') else str(w)
            if not text or len(text) > 400 or '\n' in text or not re.search(r'[./\\]|CLAUDE', text) or ' ' in text.strip():
                continue
            path = self.path(text, c.base)
            rel = self.rel(path) if path is not None else None
            if self.governed(rel):
                return self.control(rel, f'{prog} (not a known read-only program)')
        return None

    def script_on_guard(self, c, prog):
        words = [str(w) for w in c.words]
        script = next((i for i, w in enumerate(words[1:], 1) if not w.startswith('-')), None)
        if script is None or '-c' in words[1:script] or '-m' in words[1:script] or prog in self.sh.NODES and '-e' in words:
            return None
        head = words[script].replace('\\', '/')
        rel = self.rel(self.path(head, c.base) or '') or head
        if self.g.PROGRAMME_ENTRY_REL in rel or rel.startswith(('.cursor/hooks/', '.eif/runtime/')) or re.search(r'(?:^|/)\.eif/runtime/programme/', head):
            return None
        for w in words[script + 1:]:
            text = w.split('=', 1)[-1] if w.startswith('-') else w
            if not re.search(r'[./\\]|CLAUDE', text) or len(text) > 400 or re.search(r'\s', text):
                continue
            path = self.path(text, c.base)
            rel = self.rel(path) if path is not None else None
            if self.governed(rel) and re.search(r'(?i)\b(?:write|edit|patch|update|fix|set|format|replace|remove|delete)', ' '.join(words[script:])):
                return self.control(rel, f'{Path(head).name}')
            if self.governed(rel):
                self.note('CONTROL_PLANE_PROTECTED', f'{Path(head).name} was given {rel}; it may only read it')
        return None

    DOTNET = re.compile(r'''(?ix)\[(?:System\.)?IO\.(?:File|Directory|FileInfo|DirectoryInfo)\]::(\w+)\s*\(\s*(.*)''', re.S)

    def dotnet(self, c, prog):
        if c.dialect != 'ps' or '::' not in c.text and '::' not in ' '.join(c.words):
            return None
        for m in re.finditer(r'(?i)\[(?:System\.)?IO\.(File|Directory)\]::(\w+)\s*\(((?:[^()]|\([^()]*\))*)\)', c.text):
            verb = m.group(2).casefold()
            if prog not in {'iex', 'invoke-expression', 'powershell', 'pwsh', 'cmd', 'start-process', 'saps', 'start', 'icm', 'invoke-command'} and self.sh.in_quotes(c.text, m.start()):
                continue            # text that is searched, printed, saved or committed
            if verb == 'open' and re.search(r'''(?i)(?:FileMode\]::Open|['"]Open['"])\s*,\s*(?:\[(?:System\.)?IO\.FileAccess\]::Read|['"]Read['"])\s*(?:,|$)''', m.group(3)):
                continue
            if re.match(r'(?:read|exists|get|open(?:read|text)|enumerate)', verb):
                continue
            reader = self.sh.Reader('ps', c.base, dict(c.vars), {}, 1, [])
            values = []
            for part in re.split(r',(?=(?:[^\'"]*[\'"][^\'"]*[\'"])*[^\'"]*$)', m.group(3)):
                part = part.strip()
                while part.startswith('(') and part.endswith(')'):
                    part = part[1:-1].strip()
                value = self.sh._ps_expression(part, reader)
                if value is None and re.match(r'(?i)join-path\b', part):
                    reader.sink.clear()
                    reader.run(part)
                    value = self.sh.known_output(reader.sink[-1], reader) if reader.sink else None
                values.append(self.sh.word(value if value is not None else self.sh.UNKNOWN))
            if verb == 'delete':
                hit = self.delete_word(values[0], c, m.group(1).casefold() == 'directory' and '$true' in m.group(3).casefold(), 'Delete()')
            elif verb in {'copy', 'move'}:
                hit = self.copied(c, values[:1], values[1] if len(values) > 1 else None, verb, verb == 'move')
            else:
                hit = self.each(c, values[:1], verb)
            if hit:
                return hit
        return None

    # ---- inline program text ----

    PY_JOIN = re.compile(r'''(['"])((?:(?!\1)[^\\\n]|\\.)*)\1\s*(?:\+\s*)?(?=['"])(['"])((?:(?!\3)[^\\\n]|\\.)*)\3''')
    LITERAL = r'''(?:[rRbBuUfF]{0,2})(?:"((?:[^"\\\n]|\\.)*)"|'((?:[^'\\\n]|\\.)*)')'''
    PY_WRITE = re.compile(r'''(?x)\b(?:
        open\s*\(\s*(?P<open>[^()]*?(?:\([^()]*\)[^()]*?)*)\)            # judged by its mode
      | (?:os|shutil|pathlib|io|Path)\.(?P<call>remove|unlink|rmdir|removedirs|rename|renames|replace|truncate|symlink|link|chmod|makedirs|mkdir
            |rmtree|copy|copy2|copyfile|copytree|copymode|move|make_archive|unpack_archive|open)\s*\((?P<args>[^()]*(?:\([^()]*\)[^()]*)*)\)
      )''')
    PY_METHOD = re.compile(r'''\.(write_text|write_bytes|unlink|rmdir|rename|replace|touch|mkdir|symlink_to|hardlink_to|chmod|open)\s*\(''')
    PY_RUN = re.compile(r'''\b(?:subprocess\.(?:run|call|check_call|check_output|Popen|getoutput|getstatusoutput)|os\.(?:system|popen|execv\w*|execl\w*|spawn\w*|startfile)
        |child_process\.\w+|execSync|execFileSync|spawnSync|spawn|execFile|exec|system|Popen|run|check_call|check_output)\s*\(''', re.X)

    def code(self, item):
        text = item.text
        if text == self.sh.UNKNOWN:
            return 'SHELL_DENY', 'program text of unknown origin is piped into an interpreter; it cannot be shown to be free of a blocked action'
        for _ in range(3):         # decode what the code itself would decode
            found = re.search(r'''b64decode\(\s*[bB]?['"]([A-Za-z0-9+/=\s]{12,})['"]''', text) or re.search(
                r'''(?:atob\(|Buffer\.from\()\s*['"]([A-Za-z0-9+/=]{12,})['"]''', text)
            if not found:
                break
            decoded = self.sh.decode64(found.group(1)) or ''
            text = text[:found.start()] + ' ' + text[found.end():] + '\n' + decoded
        text = re.sub(r'chr\((\d{1,3})\)', lambda m: repr(chr(int(m.group(1)))), text)
        for _ in range(6):         # 'a' + 'b' and 'a' 'b' are one literal
            joined = re.sub(r'''(['"])((?:(?!\1)[^\\\n])*)\1[ \t]*\+[ \t]*(['"])((?:(?!\3)[^\\\n])*)\3''', lambda m: '"' + m.group(2) + m.group(4) + '"' if '"' not in m.group(2) + m.group(4) else m.group(0), text)
            if joined == text:
                break
            text = joined
        return (self.code_runs(item, text) or self.code_writes(item, text) or self.code_database(item, text))

    def literals(self, text):
        return [(m.group(1) if m.group(1) is not None else m.group(2)).replace('\\\\', '\\') for m in re.finditer(self.LITERAL, text)]

    def mask(self, text, lang='python'):
        """1 for each character inside a comment or a plain string: text there names a
        call but makes none. f-strings and templates run code, so they stay visible."""
        found = self.masks.get((lang, text))
        if found is not None:
            return found
        found = bytearray(len(text) + 1)
        comments = bytearray(len(text) + 1)
        if lang == 'python':
            import tokenize
            starts = [0]
            for line in text.splitlines(keepends=True):
                starts.append(starts[-1] + len(line))
            try:
                for t in tokenize.generate_tokens(io.StringIO(text, newline='').readline):
                    plain = t.type == tokenize.STRING and not re.match(r'[rR]?[fFtT]', t.string) or tokenize.tok_name[t.type] == 'FSTRING_MIDDLE'
                    if t.type == tokenize.COMMENT or plain:
                        a, b = starts[t.start[0] - 1] + t.start[1], starts[t.end[0] - 1] + t.end[1]
                        found[a:b] = b'\1' * (b - a)
                        if t.type == tokenize.COMMENT:
                            comments[a:b] = b'\1' * (b - a)
            except (tokenize.TokenError, SyntaxError, IndexError, ValueError):
                pass            # what was read up to here is right; the rest stays visible
        elif lang in {'node', 'js'}:
            for m in re.finditer(r"""(?P<c>//[^\n]*|/\*.*?\*/)|"(?:[^"\\\n]|\\.)*"|'(?:[^'\\\n]|\\.)*'|`(?:[^`\\]|\\.)*`
                    |(?:(?<=[(,=:\[!&|?{};\n])|(?<=return))[ \t]*/(?![/*])(?:[^/\\\n\[]|\\.|\[(?:[^\]\\\n]|\\.)*\])+/""", text, re.S | re.X):
                if not m.group(0).startswith('`') or '${' not in m.group(0):
                    found[m.start():m.end()] = b'\1' * (m.end() - m.start())
                    if m.group('c'):
                        comments[m.start():m.end()] = b'\1' * (m.end() - m.start())
        self.masks[(lang, text)] = found
        self.masks[(lang, text, 'comments')] = comments
        return found

    def masked(self, text, comments=False, lang='python'):
        """The text without its comments (or without its comments and strings)."""
        mask = self.mask(text, lang)
        if comments:
            mask = self.masks[(lang, text, 'comments')]
        return ''.join(' ' if hide and ch != '\n' else ch for ch, hide in zip(text, mask))

    def calls(self, pattern, text, lang):
        mask = self.mask(text, lang)
        return [m for m in re.finditer(pattern, text) if not mask[m.start()]]

    def names_at(self, text, lang='python'):
        """A function giving the names as they are at a position of the text."""
        mask, seen, names = self.mask(text, lang), [], {}
        for m in re.finditer(self.ASSIGNED, text):
            if not mask[m.start(1)]:
                value = self.path_expr(m.group(2), names)
                seen.append((m.start(1), m.group(1), value))
                names[m.group(1)] = value

        def at(pos):
            now = {}
            for where, name, value in seen:         # a function body may use a name set later
                if where < pos or name not in now:
                    now[name] = value
            return {k: v for k, v in now.items() if v is not None}
        return at

    ASSIGNED = r'(?m)(?:^|[;\n]|\bas\b|\bconst\b|\blet\b|\bvar\b)[ \t]*([A-Za-z_]\w*)\s*(?::[^=\n]+)?=(?!=)[ \t]*([^\n;]+)'

    def path_expr(self, expr, names):
        """Literal value of a simple path expression, else None."""
        text = expr.strip().rstrip(',')
        text = re.sub(r'#.*$', '', text).strip()
        text = re.sub(r'\.(?:resolve|absolute|expanduser|as_posix)\(\)', '', text)
        m = re.fullmatch(r'''(?:(?:pathlib\.)?Path|str|os\.fspath|os\.path\.(?:abspath|realpath|normpath|expanduser)|path\.resolve|open)\((.*)\)''', text, re.S)
        if m and self.balanced(m.group(1)) and len(self.split_args(m.group(1))) == 1:
            return self.path_expr(m.group(1), names)
        m = re.fullmatch(r'(.+?)\.(?:(parent)|(joinpath|with_name)\((.*)\))', text, re.S)
        if m and self.balanced(m.group(1)) and self.balanced(m.group(4) or ''):
            front = self.path_expr(m.group(1), names)
            rest = [self.path_expr(p, names) for p in self.split_args(m.group(4) or '')]
            if front is not None and None not in rest:
                return '/'.join([front, *([] if m.group(3) == 'joinpath' else ['..']), *rest])
        m = re.fullmatch(r'(?:os\.path\.join|path\.join|path\.resolve|(?:pathlib\.)?Path)\((.*)\)', text, re.S)
        if m and self.balanced(m.group(1)):
            parts = [self.path_expr(p, names) for p in self.split_args(m.group(1))]
            if not parts or None in parts:
                return None
            last = max((i for i, p in enumerate(parts) if re.match(r'[\\/]|[A-Za-z]:[\\/]', p)), default=0)
            return '/'.join(parts[last:])       # an absolute part replaces what is before it
        m = re.fullmatch(self.LITERAL, text)
        if m:
            value = m.group(1) if m.group(1) is not None else m.group(2)
            if re.match(r'[bru]*f', text, re.I) and '{' in value:
                def fill(x):
                    return names.get(x.group(1), self.sh.UNKNOWN)
                value = re.sub(r'\{([A-Za-z_]\w*)\}', fill, value)
                value = re.sub(r'\{[^}]*\}', self.sh.UNKNOWN, value)
            return value.replace('\\\\', '\\')
        if re.fullmatch(r'[A-Za-z_]\w*', text):
            return names.get(text)
        if re.search(r'''os\.environ(?:\.get\(|\[)\s*['"](\w+)['"]''', text) and not re.search(r'[+/]\s', text):
            return os.environ.get(re.search(r'''['"](\w+)['"]''', text).group(1))
        if re.fullmatch(r'''(?:Path\.home\(\)|os\.homedir\(\))''', text):
            return os.path.expanduser('~')
        if re.fullmatch(r'''(?:Path\.cwd\(\)|os\.getcwd\(\)|process\.cwd\(\))''', text):
            return '.'
        if re.fullmatch(r'''tempfile\.\w+\(.*\)|os\.tmpdir\(\)''', text):
            return tempfile.gettempdir() + '/x'
        for sep in ('/', '+'):
            parts = self.split_args(text, sep)
            if len(parts) > 1:
                values = [self.path_expr(p, names) for p in parts]
                if values[0] is not None:
                    joiner = '/' if sep == '/' else ''
                    return joiner.join(v if v is not None else self.sh.UNKNOWN for v in values)
        return None

    def loop_paths(self, text, expr, names):
        """[(path or pattern, everything below it)] a loop gives the name in `expr`, else None."""
        name = re.match(r'\s*(?:str\()?\s*([A-Za-z_]\w*)', expr or '')
        loop = name and re.search(r'\bfor\s+' + re.escape(name.group(1)) + r'\s+in\s+([^\n]+?)(?:\s*:\s*(?:$|\n|\S)|\]|\)\s*$|$)', text, re.M)
        if not loop:
            return None
        over = loop.group(1).strip()
        inner = re.fullmatch(r'(?:sorted|list|set|tuple|reversed)\((.*)\)', over)
        over = inner.group(1) if inner else over
        m = re.match(r'(.*?)\.(iterdir|glob|rglob)\((.*?)\)?$', over)
        if m and m.group(1) not in {'glob'}:
            base, pattern = self.path_expr(m.group(1), names), self.path_expr(m.group(3), names) or '*'
            if base is None:
                return None
            if m.group(2) == 'iterdir':
                return [(base + '/*', True)] if base != '.' else [('*', True)]
            deep = m.group(2) == 'rglob' or pattern.startswith('**/')
            pattern = pattern.removeprefix('**/')
            return [(base, True)] if deep and pattern in {'*', '*.*'} else [(base + ('/**/' if deep else '/') + pattern, False)]
        m = re.match(r'(?:os\.(?:listdir|scandir)|glob\.i?glob)\((.*?)\)?$', over)
        if m:
            value = self.path_expr(self.split_args(m.group(1))[0], names) if m.group(1) else '.'
            return None if value is None else [(value, False)] if 'glob' in over else [(value + '/*', True)]
        m = re.fullmatch(r'[\[(](.*?)[\])]?', over)
        if m:
            values = [self.path_expr(x, names) for x in self.split_args(m.group(1))]
            return [(v, False) for v in values] if values and None not in values else None
        return None

    @staticmethod
    def balanced(text):
        depth = 0
        for c in re.sub(r'''"(?:[^"\\]|\\.)*"|'(?:[^'\\]|\\.)*\'''', '', text):
            depth += (c in '([{') - (c in ')]}')
            if depth < 0:
                return False
        return depth == 0

    @staticmethod
    def split_args(text, sep=','):
        out, depth, quote, cur, i = [], 0, None, '', 0
        while i < len(text):
            c = text[i]
            if quote:
                cur += c
                if c == '\\':
                    cur += text[i + 1:i + 2]
                    i += 1
                elif c == quote:
                    quote = None
            elif c in '"\'':
                quote = c
                cur += c
            elif c == sep and depth == 0:
                out.append(cur)
                cur = ''
            else:
                depth += (c in '([{') - (c in ')]}')
                cur += c
            i += 1
        out.append(cur)
        return [x for x in out if x.strip()]

    def call_args(self, text, at):
        """Arguments of the call whose `(` is at text[at]."""
        end = self.sh._match_paren(text, at + 1, 'bash')
        return self.split_args(text[at + 1:end - 1])

    def receiver(self, text, at, names):
        """The expression before `.method(` at text[at]."""
        i = at
        depth = 0
        while i > 0:
            c = text[i - 1]
            if c in ')]':
                depth += 1
            elif c in '([':
                if depth == 0:
                    break
                depth -= 1
            elif depth == 0 and c in '\'"':
                j = text.rfind(c, 0, i - 1)
                if j < 0:
                    break
                i = j + 1
            elif depth == 0 and not (c.isalnum() or c in '_.'):
                break
            i -= 1
        expr = text[i:at]
        return self.path_expr(expr.strip('()') if expr.startswith('(') and expr.endswith(')') else expr, names), expr

    def code_writes(self, item, text):
        lang = item.lang
        for i, value in enumerate(item.args):
            text = re.sub(r'\b(?:sys\.argv|argv)\[' + str(i + 1) + r'\]', lambda m, v=value: repr(str(v)), text)
        names_at = self.names_at(text, lang)
        base = item.base
        bases = [(0, base)]
        for jumped in self.calls(r'''(?:os|process)\.chdir\(\s*([^)]+)\)''', text, lang):
            value = self.path_expr(jumped.group(1), names_at(jumped.start()))
            base = self.sh.join_path(base, value, 'bash') if value is not None else base
            bases.append((jumped.start(), base))
        unknown = False
        c = self.sh.Command([self.sh.word(item.lang)], [], item.base, 'bash')

        def calls(pattern, text, lang):
            for m in self.calls(pattern, text, lang):
                c.base = [b for at, b in bases if at <= m.start()][-1]
                yield m

        def judge(value, what, kind='write', recursive=False, node_dest=None):
            nonlocal unknown
            if value is None or self.sh.UNKNOWN in str(value):
                unknown = True
                if value is None or not re.match(r'^[^\x00]*[\\/]', str(value)):
                    return None
                value = str(value).split(self.sh.UNKNOWN)[0]
                value = re.sub(r'[^\\/]*$', '', value) + 'x'
            w = self.sh.word(value)
            if kind == 'delete':
                return self.delete_word(w, c, recursive, what)
            return self.each(c, [w], what)

        # open(path, mode)
        for m in calls(r'(?<![\w.])(?:io\.|codecs\.)?open\s*\(', text, lang):
            names = names_at(m.start())
            args = self.call_args(text, m.end() - 1)
            mode = next((a.split('=', 1)[-1] if '=' in a else a for a in args[1:] if re.match(r'''\s*(?:mode\s*=\s*)?[rb]*['"]''', a)), '"r"')
            if args and re.search(r'[wax+]', ''.join(self.literals(mode)) or 'r'):
                hit = judge(self.path_expr(args[0], names), "open(..., 'w')")
                if hit:
                    return hit
        for m in calls(r'(?<![\w.])(?:os|shutil)\.(\w+)\s*\(', text, lang):
            names = names_at(m.start())
            verb = m.group(1)
            args = self.call_args(text, m.end() - 1)
            if not args:
                continue
            values = [self.path_expr(a, names) for a in args]
            hit = None
            if verb in {'remove', 'unlink', 'rmdir', 'removedirs', 'rmtree'}:
                recursive = verb in {'rmtree', 'removedirs'}
                each = self.loop_paths(text, args[0], names) if values[0] is None else None
                listed = re.fullmatch('(.*[\\\\/])' + self.sh.UNKNOWN, str(values[0] or ''), re.S)
                if listed and re.search(r'\bfor\s+\w+\s+in\s+[^\n]*(?:listdir|scandir)', text):
                    each = [(listed.group(1) + '*', True)]
                for value, whole in each or []:
                    hit = hit or self.delete_word(self.sh.word(value, glob='*' in value), c, recursive or whole, f'{verb}()')
                if each is None and values[0] is None and recursive and not re.search(r'(?i)te?mp', text) and not self.allowed('destructive_data'):
                    hit = 'ACTION_DESTRUCTIVE_DATA', f'{verb}() of a folder that cannot be shown before the program runs'
                hit = hit or judge(values[0], f'{verb}()', 'delete', recursive)
            elif verb in {'copy', 'copy2', 'copyfile', 'copytree', 'symlink', 'link'} and len(values) > 1:
                hit = judge(values[1], f'{verb}()')
                if not hit and verb in {'symlink', 'link'} and values[0]:
                    hit = self.link_source(c, values[0], f'{verb}()')
            elif verb in {'rename', 'renames', 'replace', 'move'} and len(values) > 1:
                hit = judge(values[1], f'{verb}()')
                if not hit and values[0]:
                    hit = self.copied(c, [self.sh.word(values[0])], None, f'{verb}()', True)
            elif verb in {'truncate', 'chmod', 'makedirs', 'mkdir'}:
                hit = judge(values[0], f'{verb}()')
            elif verb == 'open' and len(args) > 1 and re.search(r'O_(?:WRONLY|RDWR|CREAT|TRUNC|APPEND)', args[1]):
                hit = judge(values[0], 'os.open()')
            if hit:
                return hit
        for m in calls(self.PY_METHOD, text, lang):
            names = names_at(m.start())
            verb = m.group(1)
            value, expr = self.receiver(text, m.start(), names)
            if verb == 'open':
                args = self.call_args(text, m.end() - 1)
                if not args or not re.search(r'[wax+]', ''.join(self.literals(args[0]))) or expr in {'io', 'codecs', 'os', 'gzip', 'zipfile'}:
                    continue
            if verb in {'replace', 'rename'}:
                args = self.call_args(text, m.end() - 1)
                pathish = 'Path' in expr or (value is not None and re.fullmatch(r'\w+', expr) and re.search(
                    r'\b' + re.escape(expr) + r'\s*=\s*[^\n;]*Path\(', text))
                if len(args) != 1 or not (verb == 'rename' or pathish) or expr in {'os', 'shutil'}:
                    continue
                hit = judge(self.path_expr(args[0], names), f'.{verb}()')
                if hit:
                    return hit
                if value is not None:
                    hit = self.copied(c, [self.sh.word(value)], None, f'.{verb}()', True)
                    if hit:
                        return hit
                continue
            if expr in {'os', 'shutil', 're'}:
                continue
            for each, whole in (self.loop_paths(text, expr, names) or []) if value is None and verb == 'unlink' else []:
                hit = self.delete_word(self.sh.word(each, glob='*' in each), c, whole, '.unlink()')
                if hit:
                    return hit
            hit = judge(value, f'.{verb}()', 'delete' if verb in {'unlink', 'rmdir'} else 'write')
            if hit:
                return hit
        if item.lang != 'python':
            for m in calls(r'''(?:fs(?:\.promises)?|fsp|require\(['"](?:node:)?fs(?:/promises)?['"]\)|Deno|Bun|File|FileUtils|IO)\.(\w+?)(?:Sync)?\b\s*\(?''', text, lang):
                names = names_at(m.start())
                verb = m.group(1)
                at = text.find('(', m.end() - 1)
                args = self.call_args(text, at) if at >= 0 and at - m.end() < 2 else [text[m.end():].split('\n')[0]]
                values = [self.path_expr(a, names) for a in args]
                if not values:
                    continue
                hit = None
                if verb in {'writeFile', 'appendFile', 'createWriteStream', 'mkdir', 'truncate', 'chmod', 'writeTextFile', 'write', 'touch'}:
                    hit = judge(values[0], f'{verb}()')
                elif verb in {'rm', 'unlink', 'rmdir', 'remove', 'delete', 'rm_rf', 'rm_r'}:
                    hit = judge(values[0], f'{verb}()', 'delete', 'recursive' in args[-1] or verb in {'rm_rf', 'rm_r'})
                elif verb in {'copyFile', 'cp', 'rename', 'symlink', 'link', 'mv'} and len(values) > 1:
                    hit = judge(values[1], f'{verb}()')
                    if not hit and verb in {'rename', 'mv'} and values[0]:
                        hit = self.copied(c, [self.sh.word(values[0])], None, f'{verb}()', True)
                elif verb == 'open' and len(args) > 1 and re.search(r'''['"][^'"]*[wa+]''', args[1]):
                    hit = judge(values[0], 'open()')
                if hit:
                    return hit
            for m in calls(r'''\bopen\s*\(\s*(?:my\s+)?\$?\w+\s*,\s*['"]\s*(\+?>>?|\+<)[^'"]*?([^'"\s>]*)['"]\s*(?:,\s*([^)]+))?\)''', text, lang):
                names = names_at(m.start())
                hit = judge(m.group(2) or self.path_expr(m.group(3) or '', names), 'open()')
                if hit:
                    return hit
            names = names_at(len(text))
            for m in re.finditer(r'\bunlink\s*\(?\s*([^);]+)', text) if item.lang in {'perl', 'php'} else ():
                hit = judge(self.path_expr(m.group(1), names), 'unlink', 'delete')
                if hit:
                    return hit
        if unknown:
            quoted = r'''(?:"[^"\n]*"|'[^'\n]*')'''
            named = self.governed_names(re.sub(r'(?:pathlib\.)?Path\(\s*' + quoted + r'\s*\)\.(?:read_text|read_bytes|exists|is_file|stat)\(|\bopen\(\s*' + quoted
                                               + r'''\s*(?:,\s*['"]rb?['"]\s*)?(?:,\s*encoding\s*=\s*''' + quoted + r'\s*)?\)|\breadFileSync\(\s*' + quoted, ' ', text), base)
            if named:
                return self.control(named, f'inline {item.lang} code that names it and writes to a path it computes')
            self.note('FOREIGN_PATH', f'inline {item.lang} code writes to a path it computes')
        return None

    def governed_names(self, text, base):
        """A guard file named by a literal in the code, also when split over join() or `/`."""
        flat = re.sub(r'''['"]\s*(?:,|/|\+)\s*['"]''', '/', text)
        for value in self.literals(text) + self.literals(flat):
            if len(value) > 300 or '\n' in value or not re.search(r'[./\\]|CLAUDE', value):
                continue
            path = self.path(value, base)
            rel = self.rel(path) if path is not None else None
            if rel is not None and rel not in {'.', ''} and (self.governed(rel) or (self.holds_governed(rel) and rel not in {'.git'})):
                return rel
        return None

    GRANTS = r'\b(?:issue_grant|revoke_grants|grant_cli|acknowledge_cli|operator_equivalent_cli|acknowledge|retire\w*)\s*\('

    def code_runs(self, item, text):
        """Commands the code starts: subprocess, os.system, child_process."""
        if re.search(r'eif_session|eif_guard|session_tools|session_grant|session_retry', text) and self.calls(self.GRANTS, text, item.lang):
            return 'CONTROL_PLANE_PROTECTED', 'operator grants and acknowledgements are not available to code the agent runs'
        names_at = None
        for m in self.calls(self.PY_RUN, text, item.lang):
            args = self.call_args(text, m.end() - 1)
            if not args:
                continue
            names_at = names_at or self.names_at(text, item.lang)
            first = args[0].strip()
            names = None
            cwd = next((a.split('=', 1)[1] for a in args if re.match(r'\s*cwd\s*=', a)), None)
            base = item.base
            if cwd is not None:
                names = names if names is not None else names_at(m.start())
                value = self.path_expr(cwd, names)
                base = self.sh.join_path(item.base, value, 'bash') if value is not None else base
            if first.startswith(('[', '(')) or (len(args) > 1 and args[1].strip().startswith('[')):
                listed = first if first.startswith(('[', '(')) else '[' + first + ',' + args[1].strip()[1:-1] + ']'
                names = names if names is not None else names_at(m.start())
                words = []
                for part in self.split_args(listed.strip()[1:-1] if listed.strip()[-1:] in '])' else listed.strip()[1:]):
                    value = self.path_expr(part, names)
                    if value is None and re.match(r'\s*sys\.executable', part):
                        value = 'python'
                    words.append(self.sh.word(value if value is not None else self.sh.UNKNOWN, lit=True))
                if not words or str(words[0]) == self.sh.UNKNOWN:
                    continue
                reader = self.sh.Reader('bash', base, {}, {}, 1, [])
                reader.text, reader.start = ' '.join(words), 0
                reader.resolve(self.sh.Command(words, [], base, 'bash', item.env))
                hit = self.items_keep(reader.sink)
            else:
                names = names if names is not None else names_at(m.start())
                value = self.path_expr(first, names)
                if value is None:
                    lit = re.match(self.LITERAL, first)
                    value = (lit.group(1) or lit.group(2)) if lit else None
                if value is None or (not re.search(r'[\s;&|]', value) and m.group(0).split('(')[0].strip() in {'run', 'exec', 'system', 'spawn'}
                                     and item.lang == 'python' and '.' not in m.group(0)):
                    continue
                hit = self.items_keep(self.sh.read_commands(value.replace('\\"', '"').replace("\\'", "'"), 'cmd' if NT and '\\' in value else 'bash', base))
            if hit:
                return hit
        for m in re.finditer(r'''(?:\bqx[{(/]|`)([^`})/]+)''', text) if item.lang in {'perl', 'ruby', 'php'} else ():
            hit = self.items_keep(self.sh.read_commands(m.group(1), 'bash', item.base))
            if hit:
                return hit
        for m in self.calls(r'\b(?:exec|eval)\s*\(\s*(' + self.LITERAL + r')', text, item.lang):
            inner = self.literals(m.group(1))
            if inner and inner[0] != item.text:
                hit = self.code(self.sh.Code(item.lang, inner[0].replace('\\n', '\n').replace('\\"', '"').replace("\\'", "'"), item.base, item.env))
                if hit:
                    return hit
        return None

    def items_keep(self, items):
        saved = self.context, self.items_now, self.settings, self.now
        self.settings = dict(self.now)
        try:
            return self.items(items)
        finally:
            self.context, self.items_now, self.settings, self.now = saved

    # ---- B1: protected databases ----

    SERVER_NAMES = frozenset({'pghost', 'pgport', 'pgoptions'})        # where and how, not which database

    def database_context(self, item):
        """The database this item sees: what the command set before it, and
        what `X=1 program` sets for that one program."""
        g = self.g
        prog = item.prog if isinstance(item, self.sh.Command) else ''
        if prog == 'unset':
            for w in item.words[1:]:
                self.settings.pop(str(w).casefold(), None)
        for made in [item, *self.sourced([item])] if prog in {'set-env', '.', 'source', 'export', 'declare', 'typeset', 'readonly', 'local', 'set'} else []:
            pairs = {}
            if isinstance(made, self.sh.Command) and made.prog == 'set-env':
                words = [str(w) for w in made.words[1:]]
                pairs = dict(zip(words[::2], words[1::2]))
            else:
                pairs = dict(made.env)
            for key, value in pairs.items():
                if g.DB_ENV_NAME.match(key) or key.casefold() in self.SERVER_NAMES:
                    self.settings[key.casefold()] = value
        self.now = {**self.settings, **{k.casefold(): v for k, v in item.env.items() if g.DB_ENV_NAME.match(k) or k.casefold() in self.SERVER_NAMES}}
        self.context = set()
        for value in filter(None, (v for k, v in self.now.items() if k not in self.SERVER_NAMES)):
            if self.sh.UNKNOWN in value:        # "$BASE/$DB" with a known $DB
                name = value.rsplit('/', 1)[-1].split('?')[0] if '/' in value else ''
                name = '' if self.sh.UNKNOWN in name else name
            else:
                name = g._dsn_database(value) if '://' in value else value
            if name:
                self.context.add(name.casefold())

    def sourced(self, items):
        """Commands of an environment file this command loads (`. env.sh <name>`), so
        the database it selects is known."""
        out = []
        for item in items:
            if not isinstance(item, self.sh.Command) or item.prog not in {'.', 'source'} or len(item.words) < 2:
                continue
            path = self.path(item.words[1], item.base)
            try:
                if path is None or not path.is_file() or path.stat().st_size > 65_536:
                    continue
                text = path.read_text(encoding='utf-8', errors='replace')
            except OSError:
                continue
            for i, value in enumerate(item.words[2:], 1):
                if re.fullmatch(r'[\w.:/@-]+', value):
                    text = re.sub(r'\$(?:%d(?!\d)|\{%d(?::?[-?][^}]*)?\})' % (i, i), lambda _m, v=value: v, text)
            out += self.sh.read_commands(text, 'bash', item.base)
        return out

    def protected(self, targets, text=''):
        names = {p.casefold() for p in self.rules['protected_databases'] if not self.g._dsn_fragment(p)}
        fragments = [p.casefold() for p in self.rules['protected_databases'] if self.g._dsn_fragment(p)]
        hit = sorted(set(targets) & names)
        return hit[0] if hit else next((f for f in fragments if f in text.casefold()), None)

    def flag(self, name, value):
        if name.casefold() in {x.casefold() if NT else x for x in self.rules['protected_database_flags']} | ({name.casefold()} if name in self.rules['protected_database_flags'] else set()) and str(value).strip('\'"').casefold() not in self.g._FALSY:
            return self.grant('PROTECTED_DATABASE_FLAG', f'the command sets {name}, which lets tests or tools write to a protected database')
        return None

    MIGRATORS = frozenset({'prisma', 'knex', 'typeorm', 'sequelize', 'sequelize-cli', 'drizzle-kit', 'flyway', 'liquibase', 'dbmate', 'goose', 'atlas', 'django-admin'})
    ALEMBIC = frozenset({'upgrade', 'downgrade', 'stamp'})
    READ_ONLY_SQL = re.compile(r'transaction\s+read\s+only|default_transaction_read_only\s*=\s*(?:on|true|1)|postgresql_readonly', re.I)

    def database(self, c, prog):
        if not self.rules['protected_databases'] and not self.rules['protected_database_flags']:
            return None
        g, words = self.g, [str(w) for w in c.words]
        pairs = dict(c.env)
        if prog == 'set-env':
            pairs.update(zip(words[1::2], words[2::2]))
        if prog == 'setx' and len(words) > 2:
            pairs[words[1]] = words[2]
        if prog in {'set-item', 'set-content', 'new-item', 'si'} and any(w.casefold().startswith('env:') for w in words):
            at = next(i for i, w in enumerate(words) if w.casefold().startswith('env:'))
            pairs[re.split(r'[:\\/]+', words[at], maxsplit=1)[1]] = next((w for w in reversed(words[at + 1:]) if not w.startswith('-')), '1')
        for m in re.finditer(r'''(?i)SetEnvironmentVariable\s*\(\s*['"]([^'"]+)['"]\s*,\s*['"]([^'"]*)['"]''', c.text if str(c.words[0])[:1] in '[$(' or prog in {'[void]', 'set-env'} else ''):
            pairs[m.group(1)] = m.group(2)
        for key, value in pairs.items():
            hit = self.flag(key, value)
            if hit:
                return hit
        if not self.rules['protected_databases']:
            return None
        if prog in {'npx', 'pnpx', 'bunx', 'pnpm', 'yarn', 'npm', 'bun', 'bundle', 'dlx'}:      # npx prisma ..., pnpm exec prisma ...
            at = next((i for i, w in enumerate(words[1:5], 1) if self.sh.program(w) in self.MIGRATORS), None)
            if at is not None:
                words, prog = words[at:], self.sh.program(words[at])
        targets = set()
        client = prog in g.DB_CLIENTS
        for i, w in enumerate(words):
            if client and (i and re.fullmatch(r'-[A-Za-z]*[cv]|--command|-Q|--execute|--set|--variable', words[i - 1]) or re.match(r'--(?:command|execute)=|-c.', w)):
                continue                # SQL, where `dbname=` is only text
            for dsn in g.DB_DSN.findall(w):
                name = g._dsn_database(dsn)
                if name:
                    targets.add(name.casefold())
            for m in g.LIBPQ_DBNAME.finditer(w):
                targets.add(g._unquote(m.group('v')).casefold())
        for i, w in enumerate(words[1:], 1):
            m = re.match(r'(?i)^--(?:dbname|database|db|target-db|expect-db|allow)(?:=(.*))?$', w)
            if m:
                value = m.group(1) if m.group(1) is not None else (words[i + 1] if i + 1 < len(words) else '')
                if value and '://' not in value:
                    targets.add(g._unquote(value).casefold())
            m = re.match(r'(?i)^--allow-([\w.-]+)$', w)
            if m and self.protected({m.group(1)}) and prog != 'git' and prog not in g.LEAN_READ_ONLY_PROGRAMS:
                return self.grant('PROTECTED_DATABASE_WRITE', f'--allow-{m.group(1)} permits writes to protected database {m.group(1)}')
        text = ' '.join(words)
        if prog in g.DB_CLIENTS or prog in {'sqlcmd', 'mysql', 'pgbench', 'usql', 'litecli', 'mycli', 'psql17', 'psql16', 'psql15'}:
            if prog == 'pgbench':
                if {'-S', '--select-only', '--version', '-V', '--help', '-?'} & set(words):
                    return None
                targets |= {w.casefold() for w in self.no_options(words[1:], self.CLIENT_VALUES | {'-c', '-t', '-s', '-f', '-M', '-b', '-r', '-D', '--client', '--time', '--scale', '--file'})
                            if '://' not in w and '=' not in w}
                return self.aimed(targets, text, prog)
            return self.client(c, prog, words, targets)
        if prog in {'vacuumdb', 'reindexdb', 'clusterdb'}:
            targets |= {w.casefold() for w in self.no_options(words[1:], self.CLIENT_VALUES | {'-d', '--dbname'}) if '://' not in w}
            targets |= {words[i + 1].casefold() for i, w in enumerate(words[:-1]) if w in {'-d', '--dbname'}}
            targets |= {w[2:].casefold() for w in words[1:] if re.match(r'-d\w', w)}
            targets = targets or self.context
            named = self.protected(targets, text) or ('-a' in words or '--all' in words) and self.rules['protected_databases'][0]
            return self.grant('PROTECTED_DATABASE_WRITE', f'{prog} rewrites protected database {named}') if named else None
        if prog == 'alembic' or (prog == 'flask' and 'db' in words):
            verb = next((w for w in words[1:] if w in self.ALEMBIC), None)
            if verb and not {'--sql', '--help', '-h'} & set(words):
                return self.aimed(targets, text, f'{prog} {verb}')
            return None
        at = next((i for i, w in enumerate(words[:4]) if self.sh.program(w) == 'manage.py'), None)
        if at is not None and (at == 0 or self.sh.PYTHONS.match(prog) or prog in {'uv', 'poetry', 'pipenv', 'pdm', 'coverage'}):
            verb = next((w for w in words[at + 1:] if not w.startswith('-')), '')
            if verb in {'migrate', 'flush', 'loaddata', 'reset_db', 'sqlflush'} - {'sqlflush'} and not {'--plan', '--check', '--help', '-h'} & set(words):
                return self.aimed(targets, text, f'manage.py {verb}')
        if prog == 'prisma' and words[1:3] == ['db', 'execute']:
            named = self.option(c.words, '--file')
            path = self.path(named, c.base) if named is not None else None
            try:
                body = (self.written_text(self.sh._file_key(named, c.base, c.dialect)) or path.read_text(encoding='utf-8', errors='replace')) if path is not None else c.stdin
            except OSError:
                body = None
            return self.aimed(targets, text, 'prisma db execute') if body is None or self.sql_mutates(body) else None
        if prog in self.MIGRATORS:
            if re.search(r'\b(?:migrate|deploy|push|reset|rollback|up|down|apply|seed|flush|update|migrations?:(?:run|revert|up|down|latest|undo)|schema:(?:sync|drop)|db:(?:migrate|seed|drop|create))\b', text) and not {
                    'status', 'diff', 'generate', 'validate', 'info', 'history'} & set(words[1:4]) and not re.search(
                    r'\b(?:migrate|migrations?|seed):(?:list|show|status|make|generate|create|currentVersion)\b', ' '.join(words[1:4])) and not re.search(
                    r'(?:^|\s)(?:--(?:dry-run|plan|check|help|version)|-h)(?=\s|$)', text):
                return self.aimed(targets, text, f'{prog} migration')
            return None
        script = self.runs_script(c, prog)
        if script and not re.search(r'(?:^|\s)--(?:dry-run|help)\b', text):
            applies = any(re.match(r'--(?:apply|confirm|commit|execute|write-db)(?:=|$)', w) for w in words)
            named = self.protected(targets | (self.context if applies else set()), text)
            if applies and named:
                return self.grant('PROTECTED_DATABASE_WRITE', f'{script} --apply targets protected database {named}')
            if applies and not (targets | self.context) and re.search(r'(?i)migrat|backfill|repair|seed|import|merge|dedup|\bdb\b|database|alembic|ops/', script):
                return self.grant('PROTECTED_DATABASE_WRITE', f'{script} --apply names no database, and the default one may be protected')
            hit = None if applies else self.script_database(c, script, targets)
            if hit:
                return hit
        return None

    def runs_script(self, c, prog):
        if self.sh.PYTHONS.match(prog) or prog in self.sh.NODES or prog in self.sh.SHELLS:
            return next((str(w) for w in c.words[1:] if not w.startswith('-')), None) if '-c' not in c.words[1:3] and '-e' not in c.words[1:3] else None
        return str(c.words[0]) if re.search(r'\.(?:py|sh|ps1)$', str(c.words[0])) else None

    def script_database(self, c, script, targets):
        """A script pointed at a protected database by name, whose own text writes."""
        named = self.protected(targets | self.context, ' '.join(c.words))
        if not named:
            return None
        path = self.path(script, c.base)
        try:
            if path is None or not path.is_file() or path.stat().st_size > 1_000_000 or path.suffix.lower() not in {'.py', '.sql', '.sh', '.js', '.ts', '.ps1'}:
                return None
            text = path.read_text(encoding='utf-8', errors='replace')
        except OSError:
            return None
        if re.search(r'''['"]--(?:apply|confirm|commit|execute)['"]''', text):
            return None             # it writes only with that flag, which this command lacks
        if self.mutates(text):
            return self.grant('PROTECTED_DATABASE_WRITE', f'{path.name} writes to a database and the command points it at protected database {named}')
        return None

    CLIENT_VALUES = frozenset('''-h -p -U -v -F -P -R -T -L -o --host --port --username --set --variable --pset --field-separator
--log-file --output -S -u -j --jobs -n --schema -t --table -N -E --encoding -O --owner -D --tablespace --locale -l --template'''.split())

    CLIENT_SHORT = {**dict.fromkeys(('psql', 'psql15', 'psql16', 'psql17'), 'cdfvoFPRTLhpU'), 'pg_restore': 'dfFjLnNPStTUhpI', 'dropdb': 'hpU', 'createdb': 'DElOThpU'}

    def client(self, c, prog, words, targets):
        g = self.g
        valued = self.CLIENT_VALUES
        if prog in self.CLIENT_SHORT:
            values = self.CLIENT_SHORT[prog]
            valued = {v for v in valued if v.startswith('--')} | {'-' + ch for ch in values}
            split = words[:1]
            for i, w in enumerate(words[1:], 1):        # -Atc "x" is -A -t -c "x"; -dname is -d name
                before = split[-1]
                if re.match(r'-[A-Za-z]', w) and not (len(before) == 2 and before[0] == '-' and before[1] in values and words[i - 1].endswith(before[1])):
                    for at, ch in enumerate(w[1:], 1):
                        split.append('-' + ch)
                        if ch in values:
                            split += [w[at + 1:]] if w[at + 1:] else []
                            break
                else:
                    split.append(w)
            words = split
        words = [x for w in words for m in [re.fullmatch(r'(?s)(--(?:host|port|server))=(.*)', w)] for x in ([m.group(1), m.group(2)] if m else [w])]
        host, port = (next((words[i + 1] for i, w in enumerate(words[:-1]) if w in names), self.now.get(key.casefold(), '')) for names, key in (
            ({'-h', '--host'}, 'PGHOST'), ({'-p', '--port'}, 'PGPORT')))
        self.server = f' {host}:{port or 5432}' if host and '=' not in host else ''
        sql, files, positional, i = [], [], [], 1
        info = False
        while i < len(words):
            w = words[i]
            nxt = words[i + 1] if i + 1 < len(words) else ''
            if w in {'-c', '--command', '-e', '--execute', '-Q', '-q'} and prog != 'pg_restore' and not (w in {'-q', '-e'} and prog.startswith('psql')) and nxt:
                sql.append(nxt)
                i += 2
                continue
            m = re.match(r'(?s)^(?:--command=|--execute=|-c(?=.{2})|-e(?=.{2}))(.*)$', w) if prog != 'pg_restore' else None
            if m:
                sql.append(m.group(1))
            elif re.fullmatch(r'-[A-Za-z]*c', w) and prog == 'psql' and nxt:      # -Atc "sql"
                sql.append(nxt)
                i += 2
                continue
            elif w in {'-f', '--file', '-i'} and prog != 'pg_restore':
                files.append(nxt)
                i += 2
                continue
            elif w.startswith('--file='):
                files.append(w.split('=', 1)[1])
            elif prog == 'psql' and re.match(r'-f.', w):
                files.append(w[2:])
            elif w in {'-d', '--dbname', '--database', '-D'} and nxt:
                if '://' not in nxt and '=' not in nxt:
                    targets.add(nxt.casefold())
                i += 2
                continue
            elif re.match(r'^-d\w', w):
                targets.add(w[2:].casefold())
            elif w in {'-l', '--list', '--version', '-V', '--help', '-?'} and prog != 'createdb':
                info = True
            elif w in valued:
                i += 2
                continue
            elif not w.startswith('-'):
                positional.append(w)
            i += 1
        if positional and prog not in {'pg_restore', 'sqlcmd'} and '://' not in positional[0] and '=' not in positional[0]:
            if self.sh.UNKNOWN not in positional[0]:
                targets.add(positional[0].casefold())
            else:
                known = re.split(r'[/\x00]', positional[0])[-1]
                if known:
                    targets.add(known.split('?')[0].casefold())
        elif positional and self.sh.UNKNOWN in positional[0] and '/' in positional[0]:
            known = positional[0].rsplit('/', 1)[-1].split('?')[0]
            if known and self.sh.UNKNOWN not in known:
                targets.add(known.casefold())
        if info:
            return None
        # Without a database pg_restore prints the dump as SQL.
        if prog in {'dropdb', 'createdb'} or (prog == 'pg_restore' and any(re.match(r'-d|--dbname', w) for w in words)):
            return self.aimed(targets, ' '.join(words), prog)
        for f in files:
            body = None
            path = self.path(f, c.base)
            key = self.sh._file_key(f, c.base, c.dialect)
            try:
                if path is not None and path.is_file() and path.stat().st_size < 4_000_000:
                    body = path.read_text(encoding='utf-8', errors='replace')
            except OSError:
                body = None
            sql.append(self.written_text(key) or body or ('' if f == '-' else 'drop table unknown'))
        for op, target in c.redirs:
            if op == '<' and target is not None:
                path = self.path(target, c.base)
                try:
                    sql.append(path.read_text(encoding='utf-8', errors='replace') if path.stat().st_size < 4_000_000 else 'drop table unknown')
                except (OSError, AttributeError):
                    sql.append(c.stdin or 'drop table unknown')
        if c.stdin is not None:
            sql.append(c.stdin)
        elif not sql and c.piped:
            sql.append('drop table unknown')
        # Start-Process hands on '"delete ..."' with its inner quotes, which the program then removes.
        sql = [s[1:-1] if len(s) > 2 and s[0] == s[-1] == '"' else s for s in sql]
        read_only = bool(self.READ_ONLY_SQL.search(self.now.get('pgoptions', '')))
        for text in sql:
            for m in re.finditer(r'(?im)(?:^|[\s;])\\c(?:onnect)?[ \t]+(?:-reuse-previous=\w+[ \t]+)?("[^"]+"|\'[^\']+\'|[^\s;]+)', text):
                name = m.group(1).strip('"\'')
                if self.sh.UNKNOWN in name:
                    return self.aimed(set(), '', f'{prog} with \\connect to a database that cannot be shown')
                if name != '-':
                    targets.add((g._dsn_database(name) if '://' in name else next(
                        (g._unquote(x.group('v')) for x in g.LIBPQ_DBNAME.finditer(name)), name)).casefold())
            for m in re.finditer(r'\\!\s*([^\n]+)', text):
                hit = self.items_keep(self.sh.read_commands(m.group(1), 'bash', c.base))
                if hit:
                    return hit
            hit = self.each(c, [self.sh.word(m.group(1)) for m in re.finditer(
                r'(?im)(?:^|[\s;])\\(?:(?:o|out|w|write|g|gx)[ \t]+|copy\b[^\n]*?\bto[ \t]+)([^\s|;]+)', text) if m.group(1).casefold() not in {'stdout', 'pstdout', 'program'}], f'{prog} \\o')
            if hit:
                return hit
        if any(self.sh.UNKNOWN in s and not s.replace(self.sh.UNKNOWN, '').strip() for s in sql):
            sql.append('drop table unknown')
        writes = [s for s in sql if self.sql_mutates(s)]
        if not writes or not self.sql_writes(sql, read_only):
            return None
        whole = {m.group(1).strip('"`[]').casefold() for s in writes for m in re.finditer(
            r'(?i)\b(?:drop|alter)\s+database\s+(?:if\s+exists\s+)?(["`\[]?[\w-]+["`\]]?)', s)}
        if whole:
            return self.aimed(targets | whole, ' '.join(words), 'DROP or ALTER DATABASE')
        return self.aimed(targets, ' '.join(words), f'{prog} with a statement that writes')

    def written_text(self, key):
        """Text of a file an earlier part of this same command wrote."""
        for item in self.items_now:
            if isinstance(item, self.sh.Command):
                for op, target in item.redirs:
                    if op in {'>', '>>'} and target and self.sh._file_key(target, item.base, item.dialect) == key:
                        return self.sh.known_output(item, None) or item.stdin
        return None

    SQL_MORE = re.compile(r'''(?ix)\b(?:merge\s+into|replace\s+into|call\s+\w|refresh\s+materialized|reindex\b|vacuum\s+full|cluster\s+\w|comment\s+on|lock\s+table|do\s+\$|do\s+'
        |select\b(?:(?!\bselect\b)[^;])*?\binto\s+(?!temp(?:orary)?\b)[\w."]+|\\gexec\b|\\copy\s+[\w."]+(?:\s*\([^)]*\))?\s+from|set\s+role|reassign\s+owned|setval\s*\(|nextval\s*\(
        |pg_terminate_backend|lo_(?:unlink|import)|alter\s+default|delete\s+from|security\s+label|import\s+foreign\s+schema
        |(?:create|drop|alter)\s+(?:or\s+replace\s+)?(?:unlogged|policy|procedure|routine|aggregate|cast|collation|conversion|domain|event\s+trigger|extension
            |foreign|group|user|language|procedural|trusted|large\s+object|operator|publication|rule|server|statistics|subscription|system|tablespace
            |text\s+search|transform|access\s+method|trigger|constraint|recursive\s+view)\b)''')

    SQL_TOKEN = re.compile(r"""--[^\n]*|(?P<open>/\*)|(?<![\w$])[eE]'(?:[^'\\]|\\.|'')*'|'(?:[^']|'')*'|"(?:[^"]|"")*"
        |(?P<tag>\$(?:[A-Za-z_]\w*)?\$)""", re.S | re.X)

    def sql_code(self, sql):
        """SQL without comments and with string literals emptied. What a comment
        or a string says is not SQL, and what follows it is."""
        out, i = [], 0
        while True:
            m = self.SQL_TOKEN.search(sql, i)
            if not m:
                out.append(sql[i:])
                return ''.join(out)
            out.append(sql[i:m.start()])
            i = m.end()
            text = m.group(0)
            if m.group('open'):             # comments nest in PostgreSQL
                depth = 1
                while depth:
                    n = re.compile(r'/\*|\*/').search(sql, i)
                    if not n:
                        i = len(sql)
                        break
                    depth += 1 if n.group(0) == '/*' else -1
                    i = n.end()
                out.append(' ')
            elif m.group('tag'):
                end = sql.find(text, i)
                end = len(sql) if end < 0 else end
                # The body of a function or DO block is code; any other dollar quote is a string.
                runs = re.search(r'(?i)\b(?:do|as|language\s+\w+)\s*$', ''.join(out))
                out.append(f'{text} {self.sql_code(sql[i:end])} {text}' if runs else "''")
                i = end + len(text)
            elif text.startswith('--'):
                out.append(' ')
            elif text.startswith('"'):          # "foo bar" is one name
                out.append('"' + re.sub(r'[^\w.]', '_', text[1:-1]) + '"')
            else:
                known = re.fullmatch(r"(?i)'(on|off|true|false|0|1)'", text)
                out.append(known.group(1) if known else "''")

    def sql_writes(self, sqls, read_only=False):
        """These statements, run in order in one session, write; a read-only
        transaction covers only what runs inside it."""
        text = '\n;\n'.join(self.sql_code(s) for s in sqls)
        if not read_only and not re.search(r'(?i)read\s+only|transaction_read_only', text):
            return self.sql_mutates(text)
        session, inside = read_only, read_only
        for part in text.split(';'):
            setting = re.search(r'(?i)^\s*set\s+(?:session\s+|local\s+)?default_transaction_read_only\s*(?:=|to)\s*(\w+)', part)
            only = bool(re.search(r'(?i)\bread\s+only\b', part))
            if setting and re.match(r'(?i)\s*set\s+local\b', part):
                pass                    # over with this transaction, and it covers only later ones
            elif setting:
                session = setting.group(1).casefold() in {'on', 'true', '1'}
            elif re.match(r'(?i)\s*set\s+session\s+characteristics\b', part):
                session = only
            elif re.match(r'(?i)\s*(?:begin|start\s+transaction|set\s+transaction)\b', part):
                fresh = session if not re.match(r'(?i)\s*set', part) else inside       # the default holds for transactions begun later
                inside = True if only else False if re.search(r'(?i)read\s+write', part) else fresh
            elif re.match(r'(?i)\s*(?:commit|end|rollback|abort|reset|discard)\b', part):
                session = session and not re.match(r'(?i)\s*(?:reset|discard)\b', part)
                inside = session
            elif re.search(r'(?i)read_only|read\s+write|set_config', part):
                return True
            elif not inside and self.sql_mutates(part):
                return True
        return False

    def without_temporary(self, sql):
        """The SQL without its writes to temporary tables, for as long as each exists."""
        out, temp, until_commit, begun = [], set(), set(), False
        for part in sql.split(';'):
            made = re.search(r'(?i)\b(?:temp|temporary)\s+(?:table|view)\s+(?:if\s+not\s+exists\s+)?([\w."]+)', part)
            dropped = re.match(r'(?i)\s*drop\s+(?:table|view)\s+(?:if\s+exists\s+)?([\w.",\s]+?)\s*(?:cascade|restrict)?\s*$', part)
            names = {n.strip().casefold() for n in dropped.group(1).split(',')} if dropped else set()
            if names and names <= temp:
                temp -= names
                part = ' '
            for name in temp:
                part = re.sub(r'(?i)\b(?:insert\s+into|update|delete\s+from|truncate(?:\s+table)?)\s+' + re.escape(name) + r'(?![\w.])', ' ', part)
            if made:
                dropped_at_commit = re.search(r'(?i)on\s+commit\s+drop', part)
                if not dropped_at_commit or begun:      # outside a transaction it is gone at once
                    temp.add(made.group(1).casefold())
                if dropped_at_commit:
                    until_commit.add(made.group(1).casefold())
                part = re.sub(r'(?i)\b(?:create|drop|alter)\s+(?:local\s+|global\s+)?(?:temp|temporary)\b', ' ', part)
            if re.match(r'(?i)\s*(?:rollback|abort|discard)\b', part) and not re.search(r'(?i)\bto\b', part):
                temp.clear()
                begun = False
            elif re.match(r'(?i)\s*(?:commit|end)\b', part):
                temp -= until_commit
                begun = False
            elif re.match(r'(?i)\s*(?:begin|start\s+transaction)\b', part):
                begun = True
            if re.search(r'\\c(?:onnect)?\b', part):
                temp.clear()
            out.append(part)
        return ';'.join(out)

    def without_number_truncate(self, text):
        """MySQL's TRUNCATE(number, digits) is a calculation."""
        out, at = [], 0
        for m in re.finditer(r'(?i)\btruncate\s*\(', text):
            depth, i, comma = 1, m.end(), False
            while i < len(text) and depth and text[i] != ';' and i - m.end() < 2000:
                depth += {'(': 1, ')': -1}.get(text[i], 0)
                comma = comma or text[i] == ',' and depth == 1
                i += 1
            if not depth and comma and m.start() >= at:
                out += [text[at:m.start()], ' ( ', self.without_number_truncate(text[m.end():i])]
                at = i
        return ''.join([*out, text[at:]]) if at else text

    def sql_mutates(self, sql):
        text = sql = self.sql_code(sql)
        text = re.sub(r'(?i)\b(?:create|drop|alter)\s+(?:local\s+|global\s+)?(?:temp|temporary)\b', ' ', text)
        text = self.without_temporary(sql) if re.search(r'(?i)\btemp(?:orary)?\b', sql) else text
        text = re.sub(r'(?i)\bexplain\s+(?:verbose\s+)?(?:\((?![^)]*analy[sz]e(?!\s+(?:false|off|0)\b))[^)]*\)\s*)?(?:insert\s+into|update|delete\s+from|merge\s+into)\b', ' ', text)
        text = re.sub(r'(?i)\bfor\s+(?:no\s+key\s+)?update\b', ' ', text)
        text = self.without_number_truncate(text)
        text = re.sub(r'`([^`\n]+)`|\[([A-Za-z_][\w ]*)\]', lambda m: re.sub(r'\W', '_', m.group(1) or m.group(2)), text)    # MySQL and SQL Server names
        return bool(re.search(r'(?i)\\gexec\b', text) or self.g.SQL_MUTATION.search(text) or self.SQL_MORE.search(text) or re.search(r'(?i)\bupdate\s+(?:only\s+)?[\w."]+(?:\s+(?:as\s+)?\w+)?\s+set\b', text)
                    or re.search(r'(?i)\bcopy\s+[\w."]+\s*(?:\([^)]*\))?\s+from\b', text) or re.search(r'(?i)^\s*\\i[r]?\s', sql, re.M))

    def aimed(self, targets, text, what):
        """A write whose database is protected, or cannot be shown to be another one."""
        targets = {t for t in targets if t and self.sh.UNKNOWN not in t}
        named = self.protected(targets, text + (self.server if what.split(' ')[0] in self.g.DB_CLIENTS else '')) or (self.protected(self.context, ' '.join(map(str, self.now.values()))) if not targets else None)
        if named:
            return self.grant('PROTECTED_DATABASE_WRITE', f'{what} targets protected database {named}')
        if targets or self.context:
            return None
        return self.grant('PROTECTED_DATABASE_WRITE', f'{what} names no database, and the default one may be protected')

    ORM = re.compile(r'''\b(?:SessionLocal|sessionmaker|create_engine|create_async_engine|AsyncSession|Session\s*\(|psycopg2?|asyncpg|pg8000|sqlalchemy
        |session_sync|get_db|engine\.(?:begin|connect)|MySQLdb|pymysql|new\s+(?:Client|Pool|PrismaClient)|knex)\b''', re.X)
    ORM_WRITE = re.compile(r'''(?x)\.(?:commit|bulk_save_objects|bulk_insert_mappings|bulk_update_mappings|add_all|flush|executemany|copy_from|copy_expert|create_all|drop_all)\s*\(
        |\b(?:session|db|s|sess)\.(?:add|delete|merge)\s*\(|\bcommand\.(?:upgrade|downgrade|stamp)\s*\(|\bengine\.begin\s*\(|autocommit\s*=\s*True|isolation_level\s*=\s*['"]AUTOCOMMIT
        |\.values\s*\(\s*[^)\s]|\.on_conflict_do_\w+\s*\(|\b(?:insert|update|delete)\s*\(\s*[A-Z]\w+\s*\)''')

    def mutates(self, text):
        """Program text that saves a change to a database (not one that only reads or always rolls back)."""
        stripped = self.masked(text, comments=True)
        code = self.without_strings(stripped)
        saves = re.search(r'\.commit\s*\(|\.begin\s*\(|autocommit|AUTOCOMMIT|create_all|drop_all|command\.(?:upgrade|downgrade|stamp)', code) or re.search(r'''['"]AUTOCOMMIT['"]''', stripped)
        # These save without a commit() in the text: a psycopg connection block, asyncpg, and the Node clients.
        saves = saves or not re.search(r'(?i)rollback', stripped) and re.search(
            r'\bwith\s+(?:psycopg2?\.connect\s*\(|conn(?:ection)?\s*[:,])|\basyncpg\b|\bnew\s+(?:pg\.)?(?:Client|Pool)\s*\(|\bmysql2?\b.*createConnection', code)
        sql = any(self.sql_mutates(x) for x in self.sql_literals(stripped))
        wrote = self.ORM_WRITE.search(re.sub(r"""(?x)autocommit\s*=\s*True|isolation_level\s*=\s*['"]+|\.commit\s*\(|\bengine\.begin\s*\(""", ' ', code))
        reads = any(re.match(r'(?i)\s*(?:select|with|show|explain|table)\b', x) for x in self.sql_literals(stripped)) or re.search(r'\bselect\s*\(', code)
        if not (sql or wrote or self.ORM_WRITE.search(code) and not reads):
            return False
        if self.READ_ONLY_SQL.search(stripped):     # its own transaction cannot write, unless it opens another one that can
            return bool(sql and saves)
        return bool(saves)

    def without_strings(self, text):
        text = re.sub(r'""".*?"""|\'\'\'.*?\'\'\'', '""', text, flags=re.S)
        return re.sub(self.LITERAL, '""', text)

    def sql_literals(self, text):
        found = [m.group(1) or m.group(2) for m in re.finditer(r'"""(.*?)"""|\'\'\'(.*?)\'\'\'', text, re.S)]
        return found + self.literals(re.sub(r'"""(.*?)"""|\'\'\'(.*?)\'\'\'', '""', text, flags=re.S))

    def code_database(self, item, text):
        g = self.g
        if not self.rules['protected_databases'] and not self.rules['protected_database_flags']:
            return None
        for name in self.rules['protected_database_flags']:
            if name not in text:
                continue
            text = self.masked(text, comments=True, lang=item.lang)
            for m in re.finditer(r'''(?:environ(?:\.setdefault\(|\[|\.update\(\{)|process\.env(?:\.|\[)|putenv\(|ENV\[)\s*['"]?''' + re.escape(name)
                                 + r'''['"]?\s*\]?\s*[,=:]\s*(?:str\()?['"]?([^'")\s,}]*)''', text):
                hit = self.flag(name, m.group(1))
                if hit:
                    return hit
            m = re.search(r'\b' + re.escape(name) + r'''\s*=\s*['"]([^'"]*)['"]''', text)
            if m and re.search(r'env\s*=|environ\s*\|', text):
                hit = self.flag(name, m.group(1))
                if hit:
                    return hit
        if not self.rules['protected_databases']:
            return None
        targets = {g._dsn_database(d).casefold() for d in g.DB_DSN.findall(text)} | {
            g._unquote(m.group('v')).casefold() for m in g.LIBPQ_DBNAME.finditer(text)}
        targets |= {(m.group(1) or m.group(2)).casefold() for m in re.finditer(
            r'''\b(?:database|dbname|db_name|db)\s*=\s*(?:"([\w-]+)"|'([\w-]+)')''', text)}
        targets.discard('')
        # Words inside string literals are data (a script that edits source code), not calls.
        if not (self.ORM.search(self.without_strings(text)) or targets) or not self.mutates(text):
            return None
        names = [p.casefold() for p in self.rules['protected_databases'] if not g._dsn_fragment(p)]
        siblings = {v.casefold() for v in self.literals(text) + [str(a) for a in item.args] if any(
            re.fullmatch(re.escape(n) + r'[_-][\w-]+', v.casefold()) for n in names)}
        siblings |= {m.group(0).casefold() for n in names for d in g.DB_DSN.findall(text) + self.literals(text)
                     for m in re.finditer(r'(?<=/)' + re.escape(n) + r'_[\w-]+', d.casefold())}
        return self.aimed(targets | siblings, text if any(g._dsn_fragment(p) for p in self.rules['protected_databases']) else '', f'inline {item.lang} code that saves database changes')

    def grant(self, code, reason):
        """A protected write: admitted by an operator grant for this session, else blocked."""
        g = self.g
        found = g.lean_db_grant({'root': self.root, 'data': self.data, 'grants': self.grants})
        if found is not None:
            self.note(code, f'{reason}; admitted by operator grant', enforcement='granted',
                      grant={k: found.get(k) for k in ('class', 'expires_at', 'actor', 'reason')})
            return None
        return code, f'{reason}. ' + g.grant_instructions(self.root, self.data)

    # ---- MCP ----

    READ_VERB = re.compile(r'(?i)(?:^|_)(?:get|list|read|search|fetch|find|describe|show|query_logs|snapshot|screenshot|view|status|info|guide|console|network)(?:_|$)')

    def mcp(self, name, inp):
        """MCP tools: SQL that writes, and files written to a guard file or outside the project."""
        plain = str(name or '').removeprefix('MCP:')
        values = list(self.pairs(inp))
        searches = re.search(r'(?i)search|grep|(?:^|_)find', plain) and not re.search(r'(?i)sql|quer|exec', plain)
        if self.rules['protected_databases'] and not searches:
            runs = re.search(r'(?i)sql|quer|exec|run|database|(?:^|_)db(?:_|$)|statement|migrat', plain) and not self.g.is_browser_tool(plain)
            if runs and re.search(r'(?i)shell|terminal|bash|run_command|powershell|execute_command', plain):
                runs = None             # judged as a shell command below
            texts = [v for k, v in values if k.casefold() in {'query', 'sql', 'statement', 'statements', 'ddl'} | ({'command', 'script', 'text', 'q'} if runs else set())]
            wants = [t for t in texts if self.sql_mutates(t)]
            if wants or re.search(r'(?i)apply_migration|run_migration|execute_migration', plain):
                targets = {v.casefold() for k, v in values if k.casefold() in {'database', 'dbname', 'db', 'database_name'}}
                targets |= {self.g._dsn_database(d).casefold() for _k, v in values for d in self.g.DB_DSN.findall(v)}
                self.context, self.now = set(), {}
                hit = self.aimed(targets, ' '.join(v for _k, v in values if v not in texts), f'MCP tool {plain} with a statement that writes')
                if hit:
                    return hit
        if self.READ_VERB.search(plain) and not re.search(r'(?i)write|save|create|delete|move|edit|update|download', plain):
            names = {'output', 'output_path', 'outputpath', 'save_path', 'savepath', 'download_path'}
            if re.search(r'(?i)screenshot|snapshot|pdf|console|network|export|trace', plain):
                names |= {'filename', 'filepath'}       # these save what they show
            for key, value in values:
                if re.fullmatch(r'(?i)(?:file_?)?(?:path|name)|file', key) and key.casefold() not in names and '\n' not in value and len(value) < 600:
                    path = self.path(value, self.base)
                    if path is not None and self.rel(path) is None and not self.in_temp(path) and re.search(r'[\\/]', value):
                        self.note('FOREIGN_PATH', f'MCP tool {plain} reads outside the project folders: {self.show(path)}')
        else:
            names = {'path', 'file', 'file_path', 'filename', 'filepath', 'target', 'target_file', 'target_path', 'destination', 'dest', 'output',
                     'output_path', 'outputpath', 'save_path', 'savepath', 'download_path', 'directory', 'dir', 'new_path', 'relative_path'}
        for key, value in values:
            if key.casefold() not in names or not value.strip() or '\n' in value or len(value) > 600 or re.match(r'^[a-z][\w+.-]+://', value, re.I) and not value.startswith('file:'):
                continue
            if self.g.is_browser_tool(plain) and not re.search(r'[\\/]', value):
                continue            # the browser server keeps it in its own output folder
            if re.search(r'(?i)(?:^|_)(?:delete|remove|unlink|trash)', plain) and names & {'path'}:
                hit = self.file('Delete', value, self.path(value, self.base))
                if hit:
                    return hit
            hit = self.write(self.path(value, self.base), f'MCP tool {plain}')
            if hit:
                return hit
        if re.search(r'(?i)(?:^|_)(?:move|rename)', plain):        # the old place changes too
            for key, value in values:
                if key.casefold() in {'source', 'src', 'from', 'old_path', 'source_path'} and value.strip() and '\n' not in value:
                    hit = self.write(self.path(value, self.base), f'MCP tool {plain}')
                    if hit:
                        return hit
        for key, value in values:
            if key.casefold() in {'command', 'cmd', 'shell_command'} and re.search(r'(?i)shell|terminal|exec|bash|run_command|powershell', plain) and value.strip():
                hit = self.shell(value)
                if hit:
                    return hit
        return None

    def other(self, name, inp):
        """A host tool without a mapping: its commands and write targets are judged, the rest runs."""
        values = list(self.pairs(inp))
        for key, value in values:
            if key.casefold() in {'command', 'cmd', 'script', 'shell_command'} and value.strip():
                hit = self.shell(value)
                if hit:
                    return hit
            if key.casefold() == 'code' and value.strip():
                hit = self.items([self.sh.Code('node', value, self.base), self.sh.Code('python', value, self.base)])
                if hit:
                    return hit
        keys = {k.casefold() for k, _v in values}
        if re.search(r'(?i)delete|remove|unlink|trash', name):
            for key, value in values:
                if re.fullmatch(r'(?i)(?:\w+_)?(?:paths?|files?|filename|filepath|target|directory|folder)', key) and value.strip() and '\n' not in value:
                    hit = self.file('Delete', value, self.path(value, self.base))
                    if hit:
                        return hit
        if re.search(r'(?i)write|edit|create|save|delete|remove|move|rename|notebook|patch', name) or keys & {'content', 'new_string', 'new_source'}:
            for key, value in values:
                if re.fullmatch(r'(?i)(?:\w+_)?(?:path|file|filename|filepath|destination|dest|directory)', key) and value.strip() and '\n' not in value:
                    hit = self.write(self.path(value, self.base), f'tool {name}')
                    if hit:
                        return hit
        return None

    def pairs(self, obj, key=''):
        if isinstance(obj, str):
            yield key, obj
        elif isinstance(obj, dict):
            for k, v in obj.items():
                yield from self.pairs(v, str(k))
        elif isinstance(obj, list):
            for v in obj:
                yield from self.pairs(v, key)


# Used only when reading a command failed: block if the raw text shows one of the
# six harms, so a parser fault can neither stop ordinary work nor open a hole.
COARSE = re.compile(r'''(?ix)
    \bgit\b[^\n]*\b(?:push\b[^\n]*(?:-f\b|--force|--mirror|--delete|\+|:)|reset\b[^\n]*--h|clean\b[^\n]*-\w*f|filter-(?:branch|repo)|branch\b[^\n]*-D|stash\s+(?:drop|clear)
        |update-ref|reflog\s+(?:expire|delete)|(?:add|stage|commit)\b)
  | \b(?:rm|rd|rmdir|del|remove-item|ri|rimraf)\b[^\n]*(?:-\w*r|/s\b) | \brmtree\b | \brmSync\b
  | \b(?:drop|truncate|delete\s+from|insert\s+into|alter\s+table|alembic\s+(?:upgrade|downgrade|stamp)|pg_restore|dropdb)\b
  | (?:>|\b(?:tee|cp|mv|copy|move|(?:set|add)-content|out-file|(?:copy|move|new)-item)\b)[^\n]*(?:\.\.[\\/])
  | \.cursor[\\/](?:hooks|eif-) | \.eif[\\/] | \.claude[\\/] | encodedcommand | frombase64string''')


def coarse_block(text, policy, guard):
    if COARSE.search(text or ''):
        return True
    rules = guard.enforcement(policy)
    names = rules['protected_branches'] + rules['protected_database_flags']
    return bool(re.search(r'(?i)\bgit\b[^\n]*\bpush\b', text or '')) and any(n in text for n in names) or any(
        n in (text or '') for n in rules['protected_database_flags'])
