"""The room's bounded caller for the local frame broker; every failure refuses the tool."""
import json
import multiprocessing.connection
import os
import pathlib


class FrameUnavailable(ValueError):
    pass


class FrameClient:
    def __init__(self, state=None, timeout=3):
        self.state = pathlib.Path(state) if state else pathlib.Path(os.environ["LOCALAPPDATA"]) / "tsar" / "frame"
        self.timeout = timeout

    def call(self, request):
        try:
            instance = json.loads((self.state / "instance.json").read_text(encoding="utf-8"))
            broker = instance["broker"]
            address, key = broker["address"], bytes.fromhex(broker["key"])
            if not address.startswith(r"\\.\pipe\tsar-frame-") or len(key) != 32:
                raise ValueError("invalid frame broker identity")
            with multiprocessing.connection.Client(address, family="AF_PIPE", authkey=key) as conn:
                conn.send(request)
                if not conn.poll(self.timeout):
                    raise FrameUnavailable("frame broker timed out")
                response = conn.recv()
        except (OSError, EOFError, KeyError, TypeError, ValueError) as e:
            raise FrameUnavailable(f"frame broker unavailable: {e}") from e
        if not isinstance(response, dict):
            raise FrameUnavailable("frame broker returned an invalid reply")
        if response.get("ok") is not True:
            raise FrameUnavailable(str(response.get("error", "frame broker refused the operation")))
        if not isinstance(response.get("result"), dict):
            raise FrameUnavailable("frame broker returned no result")
        return response["result"]
