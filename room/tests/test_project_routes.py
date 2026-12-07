"""oc#152 S4: project creation and map reads use the requested workspace."""
import json
import threading
import unittest
import urllib.error
import urllib.request
from unittest import mock

from room import codemap_graph, config
from room.server import make_server
from room.store import Store


class ProjectRoutes(unittest.TestCase):
    def setUp(self):
        self.srv = make_server(Store(), "tok", port=0)
        self.addCleanup(self.srv.server_close)
        self.addCleanup(self.srv.shutdown)
        self.url = f"http://127.0.0.1:{self.srv.server_address[1]}"
        self.srv.origin = self.url
        threading.Thread(target=self.srv.serve_forever, daemon=True).start()

    def request(self, path, body=None):
        req = urllib.request.Request(self.url + path, method="POST" if body is not None else "GET",
                                     data=json.dumps(body).encode() if body is not None else None,
                                     headers={"Content-Type": "application/json", "X-Room-Token": "tok",
                                              "Origin": self.url})
        try:
            with urllib.request.urlopen(req, timeout=10) as response:
                return response.status, json.loads(response.read())
        except urllib.error.HTTPError as e:
            return e.code, json.loads(e.read())

    @mock.patch("room.server.arcid.create", create=True, return_value={"project_name": "B", "theme_color": None,
                                                                      "repo_root": "C:/b", "canon_foundation": None})
    def test_create_echoes_the_record_and_refuses_unknown_keys(self, create):
        body = {"arc": "B", "project_name": "B", "repo_root": "C:/b"}
        status, out = self.request("/api/project", body)
        self.assertEqual((status, out["arc"], out["repo_root"]), (200, "B", "C:/b"))
        create.assert_called_once_with(**body)
        status, out = self.request("/api/project", dict(body, ignored="value"))
        self.assertEqual(status, 400)
        self.assertIn("ignored", out["detail"])
        create.assert_called_once()

    @mock.patch.object(config, "PROJECT_DIR", config.REPO)                     # the tsar room's own checkout gets the tsar profile
    @mock.patch.object(config, "PROJECT", "tsar")
    @mock.patch("room.server.codemap_graph.graph", return_value={"schema": 2})
    @mock.patch("room.server.projectmap.view", return_value={"files": []})
    @mock.patch("room.server.arcid.project", create=True)
    def test_maps_use_the_selected_repo_and_never_use_tsar_for_unconfigured_B(self, project, view, graph):
        project.side_effect = lambda arc: {"repo_root": "C:/b"} if arc == "B" else (
            {"repo_root": str(config.REPO)} if arc == config.ROOM_ARC else None)
        self.assertEqual(self.request("/api/projectmap?view=tree&arc=B")[0], 200)
        view.assert_called_once_with("tree", "C:/b", None)
        status, out = self.request("/api/codemap?arc=B")
        self.assertEqual(status, 404)
        self.assertIn("no code map configured for B", out["detail"])
        status, out = self.request("/api/projectmap?view=tree&arc=C")
        self.assertEqual(status, 404)
        self.assertIn("no repo configured for C", out["detail"])
        self.assertEqual(self.request("/api/codemap")[0], 200)
        project.assert_called_with(config.ROOM_ARC)
        graph.assert_called_once_with(str(config.REPO), config.ROOM_ARC, "tsar")

    @mock.patch("room.server.codemap_graph.graph", return_value={"schema": 2})
    @mock.patch("room.server.arcid.project", create=True, side_effect=lambda arc: {"repo_root": str(config.REPO)})
    def test_codemap_is_private_own_arc_only_and_takes_no_root_or_profile(self, project, graph):
        for query, status in (("?arc=", 400), ("?arc=B", 404), ("?arc=" + config.ROOM_ARC + "&root=C:/x", 400),
                              ("?arc=" + config.ROOM_ARC + "&profile=tsar", 400), ("?arc=" + config.ROOM_ARC, 200), ("", 200)):
            self.assertEqual(self.request("/api/codemap" + query)[0], status, query)
        self.assertEqual(graph.call_count, 2)                                  # only the two accepted reads built anything
        req = urllib.request.Request(self.url + "/api/codemap?arc=" + config.ROOM_ARC)      # no token: refused before any read
        with self.assertRaises(urllib.error.HTTPError) as caught:
            urllib.request.urlopen(req, timeout=10)
        self.assertEqual(caught.exception.code, 403)
        self.assertEqual(graph.call_count, 2)

    @mock.patch("room.server.codemap_graph.graph", side_effect=codemap_graph.CodemapError("the repository could not be listed"))
    @mock.patch("room.server.arcid.project", create=True, side_effect=lambda arc: {"repo_root": str(config.REPO)})
    def test_a_collection_error_is_a_named_503_not_an_empty_map(self, project, graph):
        status, out = self.request("/api/codemap")
        self.assertEqual(status, 503)
        self.assertIn("could not be listed", out["detail"])


if __name__ == "__main__":
    unittest.main()
