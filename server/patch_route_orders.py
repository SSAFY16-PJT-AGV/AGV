"""Use recorded patch routes only when they agree with the field planner."""
import json
from pathlib import Path

from mapping.patch_routes import PatchRoutes


SERVER_MAP = Path(__file__).resolve().parent / 'examples' / 'mat_ssafy_v3.json'


def load_patch_routes(map_data):
    """Check both the team map and the server's loaded map before planning."""
    # The two files can drift independently. Neither map ID alone proves that
    # the server is using the graph from which the patch routes were built.
    try:
        book = PatchRoutes()
        PatchRoutes(map_path=SERVER_MAP)
        if json.loads(SERVER_MAP.read_bytes()) != map_data:
            raise ValueError('loaded server map differs from patch route map')
    except (OSError, KeyError, TypeError) as exc:
        raise ValueError('patch route data unavailable or invalid') from exc
    return book


def mapped_leg(leg, graph, book):
    """Rebuild each patch-to-patch segment without changing the planned path.

    The field planner has already selected the initial direction and any spur
    traversal. Route-table lookups use its first outgoing node, never the
    2nd robot's timing or calibration. A discrepancy blocks the order.
    """
    nodes, edges = list(leg.nodes), list(leg.edge_ids)
    if len(edges) != len(nodes) - 1:
        raise ValueError('field route has inconsistent nodes and edges')
    patches = [i for i, node in enumerate(nodes) if graph.kind(node) == 'patch']
    for start, end in zip(patches, patches[1:]):
        if nodes[start] == nodes[end]:
            raise ValueError('patch route repeats without a distinct destination')
        try:
            mapped = book.route(nodes[start], nodes[end], via=nodes[start + 1])
            matches = (mapped['path'] == nodes[start:end + 1] and
                       mapped['edges'] == edges[start:end])
        except (KeyError, TypeError, IndexError) as exc:
            raise ValueError('patch route data unavailable or invalid') from exc
        if not matches:
            raise ValueError('patch route disagrees with planned direction or path')
        # Only the matching, already planned nodes are used in the order.
        nodes[start:end + 1] = mapped['path']
    return nodes
