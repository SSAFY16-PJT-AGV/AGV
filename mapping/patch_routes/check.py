"""저장소 루트에서 python3 -B -m mapping.patch_routes.check 로 실행한다."""
import csv
import json
import math
import unittest
from pathlib import Path

from agv.nav import NavMap, Navigator
from . import PatchRoutes


HERE = Path(__file__).resolve().parent


class CheckPatchRoutes(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.book = PatchRoutes()
        cls.data = json.loads((HERE / "routes.json").read_text(encoding="utf-8"))
        cls.graph = NavMap.load(str(HERE.parents[1] / cls.data["source"]))

    def test_routes(self):
        graph = self.graph
        patches = [n for n in graph.nodes if graph.kind(n) == "patch"]
        self.assertEqual(len(patches), 8)
        for start in patches:
            for via in [graph.edges[e]["to"] for e in graph.out[start]]:
                for goal in patches:
                    if start == goal:
                        continue
                    r = self.book.route(start, goal, via=via)
                    nav = Navigator(graph)
                    nav.set_route(r["path"], release=goal)
                    self.assertEqual(nav.allowed, set(r["edges"]))
                    self.assertEqual(nav.final, goal)
                    self.assertEqual(len(r["edges"]), len(r["path"]) - 1)
                    turns = {}
                    length = 0
                    for i, eid in enumerate(r["edges"]):
                        edge = graph.edges[eid]
                        self.assertEqual([edge["from"], edge["to"]], r["path"][i:i+2])
                        if i:
                            self.assertIn(eid, graph.next_edges(r["edges"][i-1]))
                        for side, branch in graph.branches_seen(edge["from"], edge["dir"]).items():
                            if branch == eid:
                                turns[edge["from"]] = side
                        length += self.data["edges"][edge["base"]]["map_mm"]
                    self.assertEqual(turns, r["turns"])
                    self.assertEqual(round(length, 1), r["map_mm"])
        self.assertEqual(len(self.data["routes"]), 112)

    def test_geometry_and_field(self):
        for edge in self.data["edges"].values():
            pts = edge["shape"]
            length = sum(math.hypot(a[0]-b[0], a[1]-b[1]) for a, b in zip(pts, pts[1:]))
            self.assertEqual(round(length, 1), edge["map_mm"])
        with (HERE / "distances.csv").open(encoding="utf-8", newline="") as stream:
            rows = list(csv.DictReader(stream))
        self.assertEqual(len(rows), 10)
        visits = []
        for row in rows:
            path = row["path"].split(">")
            r = self.book.route(row["color_from"], row["color_to"], via=path[1])
            self.assertEqual(r["path"], path)
            self.assertEqual(r["map_mm"], float(row["map_mm"]))
            field = self.book.observations_02(path)
            self.assertEqual(field["calibration"], row["status_02"])
            self.assertEqual(field["map_mm"], r["map_mm"])
            visits.extend(p["run"] for p in field["passes"])
        self.assertEqual(len(set(visits)), 14)

    def test_heading_and_plans(self):
        self.assertEqual(self.book.route("yellow", "purple", via="J06")["turns"], {"J06": "right"})
        self.assertEqual(self.book.route("N06", "N03", via="J06")["turns"], {"J06": "left"})
        self.assertIsNone(self.book.observations_02(["N04", "J03", "J06", "N06"]))
        with self.assertRaises(ValueError):
            self.book.route("N06", "N04", via="J03")
        self.assertEqual(len(self.book.circuit("short")), 4)
        self.assertEqual(len(self.book.circuit("outer")), 8)


if __name__ == "__main__":
    unittest.main()
