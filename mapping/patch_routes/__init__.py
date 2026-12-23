"""색패치 경로 조회. 센서, 구동부, 관제 연결을 열지 않는다."""
import hashlib
import json
from copy import deepcopy
from pathlib import Path


class PatchRoutes:
    """팀 지도와 일치하는 경로를 읽고 2호기 관측값은 별도로 제공한다."""

    def __init__(self, map_path=None):
        folder = Path(__file__).resolve().parent
        self._data = json.loads((folder / "routes.json").read_text(encoding="utf-8"))
        self._field = json.loads((folder / "field.json").read_text(encoding="utf-8"))
        source = Path(map_path) if map_path else folder.parents[1] / self._data["source"]
        raw = source.read_bytes().replace(b"\r\n", b"\n")
        if (hashlib.sha256(raw).hexdigest() != self._data["sha256_lf"]
                or self._field["map"] != self._data["map"]):
            raise ValueError("patch routes and team map do not match")
        self._names = {n["color"]: key for key, n in self._data["nodes"].items()
                       if n["kind"] == "patch"}

    def _node(self, name):
        value = name.strip()
        return self._names.get(value.lower(), value.upper())

    def route(self, start, goal, *, via):
        """via는 출발 직후 향하는 첫 이웃이다. 방향을 추측하지 않는다."""
        a, b, c = (self._node(n) for n in (start, via, goal))
        key = ">".join((a, b, c))
        route = self._data["routes"].get(key)
        if route is None:
            raise ValueError("unknown patch route or first neighbor: " + key)
        path = route["path"]
        if path[:2] != [a, b] or path[-1] != c:
            raise ValueError("inconsistent path: " + key)
        return dict(path=list(path), edges=list(route["edges"]),
                    map_mm=route["map_mm"], turns=dict(route["turns"]))

    def observations_02(self, nodes):
        """경로가 정확히 일치할 때만 2호기 자료를 조회한다. 역방향에는 전용하지 않는다."""
        return deepcopy(self._field["legs"].get(">".join(nodes)))

    def circuit(self, name):
        """검토용 구간 목록. 시작점이 반복되는 하나의 관제 명령으로 합치지 않는다."""
        if name not in ("short", "outer"):
            raise ValueError("expected short or outer")
        legs = []
        for key in self._field["plans"][name]:
            path = key.split(">")
            leg = self.route(path[0], path[-1], via=path[1])
            if leg["path"] != path or (legs and legs[-1]["path"][-1] != path[0]):
                raise ValueError("inconsistent circuit: " + key)
            legs.append(leg)
        if not legs or legs[-1]["path"][-1] != legs[0]["path"][0]:
            raise ValueError("open circuit: " + name)
        return legs
