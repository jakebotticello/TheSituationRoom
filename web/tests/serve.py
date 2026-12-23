"""The page tests' static server: `python -m http.server` with a listen backlog of 128, same command line.

The stdlib's backlog is 5. A page's parallel module requests overflow it, Windows refuses the extras, and one refused module
stops the whole page from booting (orch#562: 16 of 20 loads ready on the stdlib server, 20 of 20 at 128).

    python <tree>/web/tests/serve.py <port> --bind 127.0.0.1 --directory <tree>
"""
import runpy
import socketserver

socketserver.TCPServer.request_queue_size = 128
runpy.run_module("http.server", run_name="__main__", alter_sys=True)
