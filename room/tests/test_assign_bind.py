"""P37-29b: leading `NAME=<literal path>;` in a Bash call binds NAME for judgment only. Fixtures are judged, never executed.
Every bound call must get exactly the verdict of the same call with the path written out."""
import os
import pathlib
import tempfile
import unittest
from unittest import mock

from room import config, resolve, rules


class AssignBind(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.cwd = pathlib.Path(resolve.real(tmp.name))      # the resolver's own spelling (case, short names), as roots compare it
        (self.cwd / "work" / "sub").mkdir(parents=True)
        (self.cwd / "state").mkdir()
        self.base = self.cwd.as_posix()
        self.roots = resolve.Roots(str(self.cwd / "work"), state=self.cwd / "state",
                                   chairs=self.cwd / "chairs", projects=str(self.cwd), homes=[])

    def verdict(self, command, msys=True):
        work = str(self.cwd / "work")      # the shell's cwd is the workspace: the tmp root above it holds state\ and would judge "outside"
        return resolve.resolve("shell", [], command, work, work, roots=self.roots, msys=msys)["verdict"]

    def same_as_written(self, path, tail):
        written = f"git -C {path} status --short; sha256sum {path}/{tail}"
        bound = f"W={path}; git -C $W status --short; sha256sum $W/{tail}"
        self.assertEqual(self.verdict(bound), self.verdict(written), (bound, written))
        return self.verdict(bound)

    def test_worktree_shape_is_located_like_the_written_out_call(self):
        self.assertEqual(self.verdict("git -C $W status --short"), "unparsed")           # the control: today's answer
        self.assertEqual(self.same_as_written(f"{self.base}/work/sub", "x.py"), "in_tree")

    def test_exact_observed_asks_bound_equal_written(self):
        wt = f"{self.base}/work/sub"
        files = ["peer.py", "server.py", "tests/test_terminal.py"]
        written = (f"git -C {wt} status --short; sha256sum " + " ".join(f"{wt}/room/{f}" for f in files)
                   + f"; git --no-pager -C {wt} diff --no-textconv --no-ext-diff -- room/server.py")
        bound = (f"W={wt}; git -C $W status --short; sha256sum " + " ".join(f"$W/room/{f}" for f in files)
                 + "; git --no-pager -C $W diff --no-textconv --no-ext-diff -- room/server.py")
        self.assertEqual(self.verdict(bound), self.verdict(written))
        self.assertEqual(self.verdict(bound), "in_tree")

    def test_secret_and_outside_values_are_still_fenced(self):
        for path, tail, expected in ((f"{self.base}/state", "room.token", "secret"),
                                     (f"{self.base}/state", "x", "secret"),
                                     ("C:/Windows", "win.ini", "outside"),
                                     ("C:/Windows/System32", "drivers", "outside")):
            with self.subTest(path=path):
                self.assertEqual(self.same_as_written(path, tail), expected)

    def test_value_is_judged_even_when_never_used(self):
        self.assertEqual(self.verdict(f"W={self.base}/state; echo hi"), "secret")
        self.assertEqual(self.verdict("W=C:/Windows; echo hi"), "outside")

    def test_junction_out_of_the_tree_is_judged_by_its_target(self):
        link = self.cwd / "work" / "link"
        try:
            os.symlink("C:/Windows", link, target_is_directory=True)
        except (OSError, NotImplementedError):
            self.skipTest("no privilege to make a symlink")
        self.assertEqual(self.same_as_written(f"{self.base}/work/link", "win.ini"), "outside")

    def test_msys_drive_form_binds_like_the_drive_form(self):
        pieces = resolve._assign_pieces("W=/c/projects/x; cat $W/a", True)
        self.assertEqual(pieces, ["echo /c/projects/x", "cat /c/projects/x/a"])

    def test_unfenced_shapes_stay_unbound(self):
        for command in ('W="C:/a"; ls $W', "W='C:/a'; ls $W", 'W=C:/*; ls $W', 'W=$H/x; ls $W',
                        'W=C:/a b; ls $W', 'W=C:\\a; ls $W', 'W=C:/a; W=C:/b; ls $W', 'W=C:/a; W+=/b; ls $W',
                        'W=C:/a; export W; ls $W', 'export W=C:/a; ls $W', 'W=C:/a; ls ${W:-/}',
                        'W=C:/a; ls \\$W', 'W=C:/a; eval ls $W',
                        'W=C:/a; read W; ls $W', 'W=C:/a;', 'ls $W; W=C:/a', 'W=C:/a ls $W',
                        'W=C:/a; ls `echo $W`', 'W=C:/a; cat <<EOF\n$W\nEOF', 'W=/etc; ls $W', 'W=C:a; ls $W'):
            with self.subTest(command=command):
                self.assertIsNone(resolve._assign_pieces(command, True))

    def test_unbound_calls_ask_exactly_as_before(self):
        for command in ('W="C:/a"; ls $W', 'W=C:/a; ls ${W:-/}', 'W=C:/a; export W; ls $W', 'ls $W'):
            with self.subTest(command=command):
                self.assertEqual(self.verdict(command), "unparsed")

    def test_other_variables_and_single_quotes(self):
        self.assertEqual(self.verdict(f"W={self.base}/work; ls $W/a $X"), "unparsed")        # $X stays unknown
        self.assertEqual(resolve._assign_pieces("W=C:/a; echo '$W' $W", True), ["echo C:/a", "echo '$W' C:/a"])

    def test_powershell_reading_is_unchanged(self):
        self.assertIsNone(resolve._assign_pieces("W=C:/a; ls $W", False))
        self.assertEqual(self.verdict("W=C:/a; ls $W", msys=False), "unparsed")

    def test_one_loop_after_the_assignments_is_unrolled_over_operands(self):
        """P29-3 (orch#393): `W=<path>; ..; for f in <literal list>; do ..$W/$f..; done` is the bound text with its loop unrolled."""
        self.assertEqual(resolve._assign_pieces("W=C:/a; for p in x y; do ls $W/$p; done", True),
                         ["echo C:/a", "ls C:/a/x", "ls C:/a/y"])
        pieces = resolve._assign_pieces("W=C:/a; git -C $W rev-parse HEAD; for c in ab cd; do git -C $W show --stat $c; done; echo $W", True)
        self.assertEqual(pieces, ["echo C:/a", "git -C C:/a rev-parse HEAD", "git -C C:/a show --stat ab", "git -C C:/a show --stat cd",
                                  "echo C:/a"])
        self.assertEqual(resolve._assign_pieces("W=C:/a; V=C:/b; for d in $W $V; do git -C $d status --short; done", True),
                         ["echo C:/a", "echo C:/b", "git -C C:/a status --short", "git -C C:/b status --short"])
        # a path segment that is a shell word (`/Local/`, `/do/`) is path text, not a bail word, once the value is bound into the body
        self.assertEqual(resolve._assign_pieces("W=C:/Users/x/AppData/Local/t; for p in a b; do ls $W/$p; done", True),
                         ["echo C:/Users/x/AppData/Local/t", "ls C:/Users/x/AppData/Local/t/a", "ls C:/Users/x/AppData/Local/t/b"])

    def test_the_loop_shapes_are_located_like_the_written_out_calls(self):
        wt = f"{self.base}/work/sub"
        bound = f"W={wt}; git -C $W rev-parse HEAD; for f in a.py b.py; do sha256sum $W/$f; done"
        written = f"git -C {wt} rev-parse HEAD; sha256sum {wt}/a.py; sha256sum {wt}/b.py"
        self.assertEqual(self.verdict(bound), "in_tree")
        self.assertEqual(self.verdict(bound), self.verdict(written))
        for path, tail, expected in ((f"{self.base}/state", "room.token", "secret"), ("C:/Windows", "win.ini", "outside")):
            with self.subTest(path=path):
                self.assertEqual(self.verdict(f"W={path}; for f in {tail}; do sha256sum $W/$f; done"), expected)

    def test_a_loop_the_reviewed_grammar_will_not_read_is_none_never_the_bound_text(self):
        """The fail path: a loop-shaped rest that is not exactly one operand loop returns None, so the call asks as it did before."""
        for command in ('W=C:/a; for p in x y; do ls $W/$p; done; for q in x; do ls $W/$q; done',      # a second loop
                        'W=C:/a; for p in x; do for q in y; do ls $W/$p$q; done; done',                 # a nested one
                        'W=C:/a; for p in $LIST; do ls $W/$p; done', 'W=C:/a; for p in "x" y; do ls $W/$p; done',
                        'W=C:/a; for W in x y; do ls $W; done', 'W=C:/a; for p in x y; do W=C:/b; ls $W/$p; done',
                        'W=C:/a; for p in x y; do p=C:/b; ls $W/$p; done', 'W=C:/a; echo do; for p in x; do ls $W/$p; done',
                        'W=C:/a; echo "for"; for p in x; do ls $W/$p; done', 'W=C:/a; for p in x y; do ls $W/$p; done | sh',
                        'W=C:/a; for p in x y; do ls `echo $W/$p`; done', 'W=C:/a; for p in x y; do cat <<EOF\n$W\nEOF\ndone',
                        'W=C:/a; for p in x y; do read p; ls $W/$p; done', 'W=C:/a; while true; do ls $W; done',
                        'W=C:/a; for p in x y; do ls $W/$p; done # note', 'W=C:/a; for p in x y; do ls ${W:-/}/$p; done'):
            with self.subTest(command=command):
                self.assertIsNone(resolve._assign_pieces(command, True))

    def test_a_bound_name_where_a_command_word_stands_asks_on_the_original_text(self):
        """P29-5 owns this: the guard runs in resolve() before any unrolling, so a loop or an assignment cannot launder the command word
        into a literal. The path is in the tree, so only that guard can make these `unparsed`; the literal twins keep their verdict."""
        wt = f"{self.base}/work/sub"
        for command in (f"W={wt}; $W/tool x; for p in x; do ls $p; done", f'W={wt}; "$W/tool" x; for p in x; do ls $p; done',
                        f"W={wt}; for p in x y; do $W/tool $p; done", f'W={wt}; for p in x y; do "$W" $p; done',
                        f"W={wt}; for p in x y; do ls $p && $W/tool; done", f"W={wt}; for p in x y; do ls $p | $W/tool; done",
                        f"W={wt}; for p in x y; do echo $($W/tool); done", f"W={wt}; for p in x y; do env $W/tool $p; done",
                        f"W={wt}; for p in rm; do $p x; done", f'W={wt}; for p in rm; do "$p" x; done',
                        f"W={wt}; ls $W; for p in x; do ls $p; done; ${{W}}/tool",
                        # revw4 1139827 and 1142469: the verb hidden mid-word, behind a wrapper option, or inside an option
                        f"W={wt}; for p in m; do r$p -rf $W/x; done", f'W={wt}; for p in m; do env -i "r$p" -rf $W/x; done',
                        f"W={wt}; for p in m; do time -p r$p -rf $W/x; done", f'W={wt}; for p in m; do env -S"r$p -rf $W/x"; done'):
            with self.subTest(command=command):
                self.assertEqual(self.verdict(command), "unparsed")
        for command in (f"W={wt}; for p in x y; do ls $W/$p; done", f"W={wt}; '$W'/tool x; for p in x; do ls $p; done"):
            with self.subTest(command=command):
                self.assertEqual(self.verdict(command), "in_tree")

    def test_the_decision_layer_never_allows_the_hidden_verbs(self):
        """Full Rules for ENG, VAL and DESK: revw4's shapes are an ask to @OC, never an allow, with the bound loop in the text."""
        wt = f"{self.base}/work/sub"
        shapes = (f"W={wt}; for p in m; do r$p -rf $W/x; done", f'W={wt}; for p in m; do env -i "r$p" -rf $W/x; done',
                  f"W={wt}; for p in m; do time -p r$p -rf $W/x; done", f'W={wt}; for p in m; do env -S"r$p -rf $W/x"; done')
        work = str(self.cwd / "work")
        with mock.patch.object(resolve, "Roots", return_value=self.roots):
            for chair in ("eng", "vali", "desk"):
                policy = rules.Rules(config.RULES, roles_of=lambda c, chair=chair: (chair.upper()[:4],), permissions_of=lambda c: ())
                for command in shapes:
                    got = policy.evaluate("Bash", {"command": command}, work, work, chair=chair)
                    with self.subTest(chair=chair, command=command):
                        self.assertNotEqual(got["disposition"], "allow", got)
                        if got["disposition"] == "escalate":
                            self.assertEqual(got["to"], "@OC", got)

    def test_a_loop_before_the_assignments_or_none_at_all_is_as_before(self):
        self.assertIsNone(resolve._assign_pieces("for p in x y; do ls $p; done", True))
        self.assertEqual(resolve._assign_pieces("W=C:/a; ls $W; echo done", True), ["echo C:/a", "ls C:/a; echo done"])     # `done` alone is no loop

    def test_the_decision_layer_gets_the_written_out_verdict_through_a_loop(self):
        """Full Rules, VAL and DESK: the loop form gets the class and disposition of the straight-line form, the writes included."""
        wt, state = f"{self.base}/work/sub", f"{self.base}/state"
        cases = ((wt, "a.py b.py", "git -C {p} rev-parse HEAD; sha256sum {p}/{f}"),
                 (wt, "a.py b.py", "sha256sum {p}/{f}; git -C {p} status --short"),
                 (state, "room.token", "sha256sum {p}/{f}"), ("C:/Windows", "win.ini", "sha256sum {p}/{f}"),
                 (wt, "a.py b.py", "rm {p}/{f}"), (wt, "a.py b.py", "cp {p}/{f} {p}/{f}.bak"), (wt, "a.py b.py", "echo x > {p}/{f}"))
        with mock.patch.object(resolve, "Roots", return_value=self.roots):
            for chair in ("vali", "desk"):
                policy = rules.Rules(config.RULES, roles_of=lambda c, chair=chair: (chair.upper()[:4],), permissions_of=lambda c: ())
                for path, names, body in cases:
                    files = names.split()
                    loop = f"W={path}; for f in {names}; do " + body.format(p="$W", f="$f") + "; done"
                    flat = "; ".join(body.format(p=path, f=f) for f in files)
                    work = str(self.cwd / "work")
                    got = policy.evaluate("Bash", {"command": loop}, work, work, chair=chair)
                    want = policy.evaluate("Bash", {"command": flat}, work, work, chair=chair)
                    with self.subTest(chair=chair, loop=loop):
                        self.assertEqual((got["class"], got["disposition"]), (want["class"], want["disposition"]), (got, want))

    def test_the_decision_layer_gets_the_written_out_verdict(self):
        policy = rules.Rules(config.RULES, roles_of=lambda chair: ("VAL",), permissions_of=lambda chair: ())
        cases = ((f"{self.base}/work/sub", "x.py"), (f"{self.base}/state", "room.token"), ("C:/Windows", "win.ini"))
        with mock.patch.object(resolve, "Roots", return_value=self.roots):
            for path, tail in cases:
                written = policy.evaluate("Bash", {"command": f"sha256sum {path}/{tail}; git -C {path} rev-parse --short HEAD"},
                                          str(self.cwd / "work"), str(self.cwd / "work"), chair="vali")
                bound = policy.evaluate("Bash", {"command": f"W={path}; sha256sum $W/{tail}; git -C $W rev-parse --short HEAD"},
                                        str(self.cwd / "work"), str(self.cwd / "work"), chair="vali")
                with self.subTest(path=path):
                    self.assertEqual((bound["class"], bound["disposition"]), (written["class"], written["disposition"]), (bound, written))


PYCHECK = ("python -c \"import ast,sys;[ast.parse(open(p,encoding='utf-8').read(),p) for p in sys.argv[1:]];print('ok')\" "
           "{w}/room/a.py {w}/room/tests/b.py; Get-FileHash -Algorithm SHA256 {w}/room/a.py, {w}/room/tests/b.py | "
           "ForEach-Object { \"$($_.Hash.ToLower()) $($_.Path | Split-Path -Leaf)\" }")      # room:1483913's shape


class PowerShellAssignBind(unittest.TestCase):
    """P54-7 (orch#538): leading `$name = '<literal path>';` in a PowerShell call binds `$name` for judgment only, the P37-29b sibling.
    Every bound call must get exactly the verdict of the same call with the path written out; anything else returns None and asks."""
    setUp = AssignBind.setUp

    def verdict(self, command):
        work = str(self.cwd / "work")
        return resolve.resolve("shell", [], command, work, work, roots=self.roots, msys=False)["verdict"]

    def same_as_written(self, path, template):
        bound = f"$w = '{path}'; " + template.replace("{w}", "$w")
        written = template.replace("{w}", path)
        self.assertEqual(self.verdict(bound), self.verdict(written), (bound, written))
        return self.verdict(bound)

    def test_the_asked_shape_is_located_like_the_written_out_call(self):
        wt = f"{self.base}/work/sub"
        self.assertEqual(self.verdict(PYCHECK.replace("{w}", "$w")), "unparsed")          # the control: today's answer
        self.assertEqual(self.same_as_written(wt, PYCHECK), "in_tree")
        for command in (f"$w='{wt}'; git -C $w status --short", f"$w='{wt}'\ngit -C $w status --short",
                        f"$W = '{wt}';git -C $w status --short", f"$w='{wt}'; git -C ${{w}} status --short",
                        f"$w='{wt}'; $v='{wt}/room'; Get-FileHash $w/a.py, $V/b.py"):
            with self.subTest(command=command):
                self.assertEqual(self.verdict(command), "in_tree")

    def test_the_validators_hash_readout_with_the_verb_first_leaf_name_is_located(self):
        """P54-7 (room:1499981, 1500054, 1500150, 1500216): `$w='<path>'; Get-FileHash "$w/a","$w/b" | ForEach-Object { "$($_.Hash)
        $(Split-Path $_.Path -Leaf)" }` asked because the formatter spelled the leaf name verb first; the binder was never the cause."""
        wt = f"{self.base}/work/sub"
        readout = 'Get-FileHash -Algorithm SHA256 "{w}/a.py","{w}/b.py" | ForEach-Object { "$($_.Hash) $(Split-Path $_.Path -Leaf)" }'
        self.assertEqual(self.same_as_written(wt, readout), "in_tree")
        listen = "Get-NetTCPConnection -State Listen -LocalPort 9333 -ErrorAction SilentlyContinue | Select-Object LocalPort,OwningProcess; "
        self.assertEqual(self.same_as_written(wt, listen + readout), "in_tree")
        self.assertEqual(self.same_as_written(wt, readout.replace("$_.Hash", "$_.Hash.Substring(0,8)")), "in_tree")
        for path, tail, expected in ((f"{self.base}/state", "room.token", "secret"), ("C:/Windows/System32", "drivers", "outside")):
            self.assertEqual(self.same_as_written(path, 'Get-FileHash "{w}/' + tail + '" | ForEach-Object { "$($_.Hash) $(Split-Path $_.Path -Leaf)" }'), expected)
        stray = readout.replace("-Leaf)", "-Leaf -Resolve)")            # a spelling that is not the one: the string stays a judged word
        self.assertEqual(self.verdict(f"$w = '{wt}'; " + stray.replace("{w}", "$w")), "unparsed")

    def test_secret_and_outside_values_are_still_fenced(self):
        for path, tail, expected in ((f"{self.base}/state", "room.token", "secret"), (f"{self.base}/state", "x", "secret"),
                                     ("C:/Windows", "win.ini", "outside"), ("C:/Windows/System32", "drivers", "outside")):
            with self.subTest(path=path):
                self.assertEqual(self.same_as_written(path, "Get-FileHash {w}/" + tail), expected)

    def test_value_is_judged_even_when_never_used(self):
        self.assertEqual(self.verdict(f"$w='{self.base}/state'; Get-Date"), "secret")
        self.assertEqual(self.verdict("$w='C:/Windows'; Get-Date"), "outside")

    def test_unfenced_shapes_stay_unbound(self):
        for command in ('$w="C:/a"; ls $w', "$w='C:/a'+'/b'; ls $w", "$w=$o; ls $w", "$w='C:/a/$v'; ls $w", "$w='a/b'; ls $w",
                        "$w='C:\\a'; ls $w", "$w='C:/a b'; ls $w", "$w='C:/a,b'; ls $w", "$w='C:/a@b'; ls $w", "$w='C:/a+b'; ls $w",
                        "$w='C:/*'; ls $w", "$w='/c/a'; ls $w", "$w='C:a'; ls $w", "$w='C:/a'; $w='C:/b'; ls $w", "$w='C:/a'; $W='C:/b'; ls $w",
                        "$w='C:/a';", "ls $w; $w='C:/a'", "Get-Date; $w='C:/a'; ls $w", "$w='C:/a' ls $w", "$w='C:/a'; ls $w.Length",
                        "$w='C:/a'; ls $w:x", "$w='C:/a'; ls $w[0]", "$w='C:/a'; ls @'\n$w\n'@", "$w='C:/a'; ls $w # note"):
            with self.subTest(command=command):
                self.assertIsNone(resolve._assign_pieces(command, False))

    def test_every_reassignment_form_is_none(self):
        for text in ("$w = 'C:/b'", "$w='C:/b'", "$W = 'C:/b'", "${w} = 'C:/b'", "${W}='C:/b'", "$w += '/b'", "$w -= 1", "$w *= 2", "$w /= 2",
                     "$w %= 2", "$w ??= 'C:/b'", "$w++", "$w--", "++$w", "--$w", "$x, $w = 1, 2", "$w, $x = 1, 2", "${w}++",
                     "$w =\t'C:/b'", "if ($true) { $w = 'C:/b' }", "& { $w = 'C:/b' }", "'x' | ForEach-Object { $w += $_ }"):
            with self.subTest(text=text):
                self.assertIsNone(resolve._assign_pieces(f"$w='C:/a'; ls $w; {text}; ls $w", False))
        for text in ("$w -eq 'C:/b'", "$w == 1", "$wx = 1", "$w2 = 1"):               # not a change of `$w`: still bound
            with self.subTest(text=text):
                self.assertIsNotNone(resolve._assign_pieces(f"$w='C:/a'; ls $w; {text}", False))

    def test_a_word_that_can_change_the_variable_is_none_outside_quotes_only(self):
        for text in ("Set-Variable w x", "sv w x", "New-Variable w x", "Get-ChildItem -OutVariable w", "iex 'x'", "Invoke-Expression 'x'",
                     "ls variable:w", "[ref]$o", "foreach ($p in 'a') { ls $p }", "while ($false) { }", "switch (1) { }", "$ExecutionContext.SessionState",
                     "ls $(Set-Variable w x)", "ls \"$(Set-Variable w x)\""):
            with self.subTest(text=text):
                self.assertIsNone(resolve._assign_pieces(f"$w='C:/a'; ls $w; {text}", False))
        for text in ("python -c \"[1 for p in range(3)]\"", "git commit -m 'set the variable'", "Write-Output 'Set-Variable w x'"):
            with self.subTest(text=text):
                self.assertIsNotNone(resolve._assign_pieces(f"$w='C:/a'; ls $w; {text}", False))

    def test_other_variables_and_single_quotes(self):
        self.assertEqual(self.verdict(f"$w='{self.base}/work'; ls $w/a $x"), "unparsed")        # $x stays unknown
        self.assertEqual(resolve._assign_pieces("$w='C:/a'; echo '$w' $w ${W} \"$w/b\"", False),
                         ["echo C:/a", "echo '$w' C:/a C:/a \"C:/a/b\""])

    def test_nine_assignments_bind_nothing_and_eight_bind(self):
        """revw 1486954: the ninth leading assignment unbinds the whole form, used or not, so no value goes unjudged."""
        head = "".join(f"$v{i}='C:/a{i}'; " for i in range(9))
        for rest in ("ls $v0 $v8", "ls $v0"):
            with self.subTest(rest=rest):
                self.assertIsNone(resolve._assign_pieces(head + rest, False))
        self.assertEqual(self.verdict(head + "ls $v0"), "unparsed")                              # the ninth's `$v8=` word stays unknown
        eight = "".join(f"$v{i}='C:/a{i}'; " for i in range(8))
        self.assertEqual(len(resolve._assign_pieces(eight + "ls $v0 $v7", False)), 9)             # eight values and the rest

    def test_a_bound_name_where_a_command_word_stands_asks_on_the_original_text(self):
        for command in ("$w='C:/a/x.ps1'; & $w", "$w='C:/a/x.ps1'; . $w", "$w='C:/a'; & $w/x.ps1 1", "$w='C:/a'; & \"$w/x.ps1\""):
            with self.subTest(command=command):
                self.assertEqual(self.verdict(command), "unparsed")

    def test_the_decision_layer_gets_the_written_out_verdict(self):
        policy = rules.Rules(config.RULES, roles_of=lambda chair: ("ENG",), permissions_of=lambda chair: ())
        work = str(self.cwd / "work")
        live_rules = pathlib.Path(config.RULES)
        cases = ((f"{self.base}/work/sub", "x.py", "allow"), (f"{self.base}/state", "room.token", "deny"), ("C:/Windows", "win.ini", None),
                 (live_rules.parent.as_posix(), live_rules.name, "not allow"))
        with mock.patch.object(resolve, "Roots", return_value=self.roots):
            for path, tail, expected in cases:
                written = policy.evaluate("PowerShell", {"command": f"Get-FileHash {path}/{tail}"}, work, work, chair="engi")
                bound = policy.evaluate("PowerShell", {"command": f"$w = '{path}'; Get-FileHash $w/{tail}"}, work, work, chair="engi")
                with self.subTest(path=path):
                    self.assertEqual((bound["class"], bound["disposition"]), (written["class"], written["disposition"]), (bound, written))
                    if expected == "not allow":
                        self.assertNotEqual(bound["disposition"], "allow", bound)
                    elif expected:
                        self.assertEqual(bound["disposition"], expected, bound)
            chained = policy.evaluate("PowerShell", {"command": f"$w = '{self.base}/work/sub'; Get-FileHash $w/x.py; Set-Content C:/x/y 1"},
                                      work, work, chair="engi")
            self.assertNotEqual(chained["disposition"], "allow", chained)                        # the write keeps its own verdict


if __name__ == "__main__":
    unittest.main()
