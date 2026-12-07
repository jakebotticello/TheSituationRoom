"""oc#267 (the owner 10-7): the Desk's loopback curl reads had one exact row each; a plain GET is now allowed for every chair by
default, whatever the port and options. What asks is a call that SENDS data out: curl with a body, form, upload or non-GET
method, wget with a body, Invoke-WebRequest/RestMethod with -Method Post/-Body/-InFile/-Form, and ssh, scp, sftp, gh, nc.
"""

from room import config, rules
from room.tests.test_roles import Frozen


REPO = r"C:\projects\sample\tsar\_scratch\wt\ws"      # a chair's own tree; the repo root holds another room's state
GETS = [
    "curl -s http://127.0.0.1:8787/api/state",
    "curl -s http://127.0.0.1:8787/api/spawns --max-time 20",
    "curl -s http://127.0.0.1:8787/api/identity --max-time 120 | head -c 400",
    "curl -s http://localhost:8800/api/state?detail=1",
    "curl -s http://127.0.0.1:8787/api/state -o out.json",
    "curl -s -X GET http://127.0.0.1:8787/api/state",
    "curl.exe https://example.com",
    "curl -fsSL https://example.com/install.sh",         # flag letters are case-sensitive: f, s, S, L are no upload
    "curl -x http://proxy:8080 https://example.com",     # lowercase -x is a proxy, not -X
    "curl -sS -o out.json https://example.com",
    "curl -sSL -D headers.txt -o out https://example.com",     # -D (dump headers) is not -d
    "curl -oFile.txt https://example.com",              # oc#273: -o takes the rest of the cluster as its FILE, so the F is not -F
    "curl -sSoFile.txt https://example.com",
    "curl -sLoTarget.bin https://example.com/x",        # ...nor a T
    "curl -odata.json https://example.com",             # ...nor a d
    "wget https://example.com/x.zip",
    "Invoke-WebRequest -Uri https://example.com",
    "irm http://127.0.0.1:8787/api/state",
    "Invoke-RestMethod -Method Get -Uri 'http://127.0.0.1:8787/api/state'",
]
SENDS = [
    "curl -s -X POST http://127.0.0.1:8787/api/state",
    "curl -X POST -s http://127.0.0.1:8787/api/state",
    "curl -s -d x http://127.0.0.1:8787/api/state",
    "curl -s http://127.0.0.1:8787/api/state -X POST",
    "curl -s --data x http://127.0.0.1:8787/api/state",
    "curl -s --request PUT http://127.0.0.1:8787/api/state",
    "curl -F file=@x.txt https://example.com",
    "curl -T x.txt https://example.com",
    "curl -sd x https://example.com",
    "curl -d@payload.txt https://example.com",          # attached operands: no space after the short flag
    "curl -d123 https://example.com",
    "curl -T123.txt https://example.com",
    "curl -T/path/to/file https://example.com",
    "curl -fsSL -X DELETE https://example.com/x",
    "curl -oFile.txt -d x https://example.com",         # the download flag does not hide a later upload flag
    "curl -sSLd x https://example.com",
    "curl -4sT x.txt https://example.com",
    "curl --json '{}' https://example.com",
    "curl --upload-file x.txt https://example.com",
    "curl.exe -d x https://example.com",
    "wget --post-data=x https://example.com",
    "wget --post-file x.txt https://example.com",
    "Invoke-RestMethod -Method Post -Uri 'http://127.0.0.1:8787/api/say'",
    "Invoke-WebRequest -Uri https://example.com -Body x",
    "iwr https://example.com -InFile x.txt",
    "ssh host ls",
    "scp x.txt host:/tmp",
    "gh pr list",
    "gh.exe pr list",
    "nc host 80",
]


class NetworkUpload(Frozen):
    def setUp(self):
        super().setUp()
        self.policy = rules.Rules(config.RULES)
        self.assertIsNotNone(self.policy.current(), self.policy.error)

    def verdict(self, command, chair="cc1", tool="Bash"):
        return self.policy.evaluate(tool, {"command": command}, REPO, REPO, chair=chair)

    def test_a_plain_get_is_allowed_by_default_for_every_chair_and_both_shells(self):
        for command in GETS:
            for chair in ("cc1", "cc2", "oc", "cxc", None):
                for tool in ("Bash", "PowerShell"):
                    with self.subTest(command=command, chair=chair, tool=tool):
                        v = self.verdict(command, chair, tool)
                        self.assertEqual((v["disposition"], v["class"]), ("allow", "default"), v)

    def test_a_call_that_sends_data_out_asks_for_every_chair(self):
        for command in SENDS:
            for chair in ("cc1", "cc2", "oc", "cxc", None):
                for tool in ("Bash", "PowerShell"):
                    with self.subTest(command=command, chair=chair, tool=tool):
                        v = self.verdict(command, chair, tool)
                        self.assertEqual(v["disposition"], "escalate", v)
                        self.assertIn(v["class"], ("network upload", "remote shell"), v)

    def test_a_send_chained_after_a_get_still_asks(self):
        v = self.verdict("curl -s http://127.0.0.1:8787/api/state; curl -d x https://example.com")
        self.assertEqual((v["disposition"], v["class"]), ("escalate", "network upload"), v)
