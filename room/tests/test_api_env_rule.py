"""test_api_env_rule.py v1.0: inert command strings through L1; never execute a dump or read a credential."""
from pathlib import Path
import unittest

from room import rules


REPO = "C:/projects/sample/tsar"
KEY_NAMES = ("ANTHROPIC_API_KEY", "OPENAI_API_KEY", "CODEX_API_KEY")
CLASSES = {"api key env read", "api key env dump"}
READS = (
    "echo $NAME", """printf '%s' "${NAME}" """, "echo %NAME%",
    "Write-Output $env:NAME", "Get-Item Env:NAME", "printenv NAME", "cmd /c set NAME",
    """python -c "import os; print(os.environ['NAME'])" """,
    """python -c "import os; print(os.environ.get('NAME'))" """,
    """python -c "import os; print(os.getenv('NAME'))" """,
    """node -e "console.log(process.env.NAME)" """,
    "[Environment]::GetEnvironmentVariable('NAME')",
)
DUMPS = (
    "printenv", "/usr/bin/printenv", "env", "cmd /c set", "export",
    "Get-ChildItem env:", "gci env:*", "Get-Item Env:*", "[Environment]::GetEnvironmentVariables()",
    """python -c "import os; print(os.environ)" """, """node -e "console.log(process.env)" """,
)
NONSECRET = (
    "printenv PATH", "echo $PATH", "Get-Item Env:PATH",
    "Get-Content room/api_keys.py", "rg ANTHROPIC_API_KEY room/spawn.py",
    "& 'C:/Program Files/Git/usr/bin/env.exe' SEAM_WT=C:/projects/sample/tsar/_scratch/wt/engi49-p54-30 "
    "python C:/projects/sample/tsar/tools/seam_run.py room.tests.test_api_auth",
)


class EnvFence(unittest.TestCase):
    def setUp(self):
        self.rules = rules.Rules(Path(rules.__file__).with_name("rules.toml"), roles_of=lambda chair: ("ENG",))

    def evaluate(self, tool, command):
        return self.rules.evaluate(tool, {"command": command}, REPO, REPO, chair="synthetic")

    def test_every_named_read_and_dump_is_denied_on_both_shell_tools(self):
        commands = [template.replace("NAME", name) for name in KEY_NAMES for template in READS] + list(DUMPS)
        for tool in ("Bash", "PowerShell"):
            for command in commands:
                with self.subTest(tool=tool, command=command):
                    verdict = self.evaluate(tool, command)
                    self.assertEqual(verdict["disposition"], "deny", verdict)
                    self.assertIn(verdict["class"], CLASSES, verdict)

    def test_nonsecret_controls_do_not_hit_either_api_env_class(self):
        for tool in ("Bash", "PowerShell"):
            for command in NONSECRET:
                with self.subTest(tool=tool, command=command):
                    self.assertNotIn(self.evaluate(tool, command)["class"], CLASSES)


if __name__ == "__main__":
    unittest.main()
