"""Small two-layer grid router used by generate.py.

KiCad has no built-in autorouter, and this board has a handful of nets, so a
plain Dijkstra maze router on a 0.25 mm grid is enough. Clearances are not
hard-coded here: generate.py passes a ``rules(net_class, obstacle)`` callback
that returns the edge-to-edge gap a new track of that class must keep from
the obstacle (6 mm mains<->SELV, 2.5 mm mains<->mains, and so on). The router
only guarantees those gaps approximately (grid + margin); KiCad's DRC,
run in CI against heating-controller.kicad_dru, is the real check.
"""

import heapq
import math

import numpy as np


# --------------------------------------------------------------------------
# Shapes. Every copper/edge object is a circle, a stadium (segment with a
# radius) or a rounded rectangle; distance() is vectorised over grid arrays.


class Circle:
    def __init__(self, cx, cy, r):
        self.cx, self.cy, self.r = cx, cy, r

    def bbox(self):
        return (self.cx - self.r, self.cy - self.r, self.cx + self.r, self.cy + self.r)

    def distance(self, X, Y):
        return np.hypot(X - self.cx, Y - self.cy) - self.r


class Stadium:
    def __init__(self, ax, ay, bx, by, r):
        self.ax, self.ay, self.bx, self.by, self.r = ax, ay, bx, by, r

    def bbox(self):
        return (min(self.ax, self.bx) - self.r, min(self.ay, self.by) - self.r,
                max(self.ax, self.bx) + self.r, max(self.ay, self.by) + self.r)

    def distance(self, X, Y):
        dx, dy = self.bx - self.ax, self.by - self.ay
        L2 = dx * dx + dy * dy
        if L2 == 0:
            return np.hypot(X - self.ax, Y - self.ay) - self.r
        t = np.clip(((X - self.ax) * dx + (Y - self.ay) * dy) / L2, 0.0, 1.0)
        return np.hypot(X - (self.ax + t * dx), Y - (self.ay + t * dy)) - self.r


class RoundRect:
    def __init__(self, cx, cy, hx, hy, rr=0.0):
        self.cx, self.cy, self.hx, self.hy, self.rr = cx, cy, hx, hy, rr

    def bbox(self):
        return (self.cx - self.hx, self.cy - self.hy, self.cx + self.hx, self.cy + self.hy)

    def distance(self, X, Y):
        qx = np.abs(X - self.cx) - (self.hx - self.rr)
        qy = np.abs(Y - self.cy) - (self.hy - self.rr)
        outside = np.hypot(np.maximum(qx, 0), np.maximum(qy, 0))
        inside = np.minimum(np.maximum(qx, qy), 0)
        return outside + inside - self.rr


class Outline:
    """Distance to the inside of a rectangular board edge (positive inside)."""

    def __init__(self, x0, y0, x1, y1):
        self.x0, self.y0, self.x1, self.y1 = x0, y0, x1, y1

    def bbox(self):
        return (self.x0, self.y0, self.x1, self.y1)

    def distance(self, X, Y):
        return np.minimum(np.minimum(X - self.x0, self.x1 - X),
                          np.minimum(Y - self.y0, self.y1 - Y))


class Obstacle:
    """A piece of copper (or edge/hole) the router must respect.

    kind: 'copper', 'edge' or 'hole'. layers: subset of {0, 1} (F.Cu, B.Cu).
    tags: free-form strings the rules callback can look at (e.g. 'ref:J7').
    """

    def __init__(self, shape, layers, net=None, cls=None, kind="copper", tags=()):
        self.shape = shape
        self.layers = tuple(layers)
        self.net = net
        self.cls = cls
        self.kind = kind
        self.tags = set(tags)
        self.slc = None
        self.dist = None


class RouteError(RuntimeError):
    def __init__(self, net, msg):
        super().__init__(msg)
        self.net = net  # the net that could not be routed


class Router:
    MAX_REACH = 12.5  # mm: largest clearance + half width we ever ask for

    def __init__(self, x0, y0, x1, y1, grid, rules, margin=0.05):
        self.x0, self.y0, self.g = x0, y0, grid
        self.nx = int(round((x1 - x0) / grid)) + 1
        self.ny = int(round((y1 - y0) / grid)) + 1
        xs = x0 + np.arange(self.nx) * grid
        ys = y0 + np.arange(self.ny) * grid
        self.X, self.Y = np.meshgrid(xs, ys)
        self.rules = rules
        # Every emitted track vertex is a cell centre that passed the check,
        # and distance to a convex obstacle sags by well under 0.02 mm along
        # one 0.35 mm diagonal step, so a small fixed margin is enough.
        self.margin = margin
        self.obstacles = []
        self.tracks = []  # (net, layer, (x0, y0), (x1, y1), width)
        self.vias = []    # (net, (x, y), diameter, drill)

    # -- obstacle bookkeeping ------------------------------------------------
    def add(self, obs):
        if obs.kind == "edge" and isinstance(obs.shape, Outline):
            # Positive inside the board: that is the gap to the edge.
            obs.slc = (slice(0, self.ny), slice(0, self.nx))
            obs.dist = obs.shape.distance(self.X, self.Y)
        else:
            bx0, by0, bx1, by1 = obs.shape.bbox()
            R = self.MAX_REACH
            ix0 = max(0, int(math.floor((bx0 - R - self.x0) / self.g)))
            iy0 = max(0, int(math.floor((by0 - R - self.y0) / self.g)))
            ix1 = min(self.nx, int(math.ceil((bx1 + R - self.x0) / self.g)) + 1)
            iy1 = min(self.ny, int(math.ceil((by1 + R - self.y0) / self.g)) + 1)
            obs.slc = (slice(iy0, iy1), slice(ix0, ix1))
            obs.dist = obs.shape.distance(self.X[obs.slc], self.Y[obs.slc])
        self.obstacles.append(obs)
        return obs

    def cell(self, x, y):
        return (int(round((y - self.y0) / self.g)), int(round((x - self.x0) / self.g)))

    def xy(self, iy, ix):
        return (self.x0 + ix * self.g, self.y0 + iy * self.g)

    # -- per-net maps ----------------------------------------------------------
    def _blocked(self, net, cls, radius):
        blk = np.zeros((2, self.ny, self.nx), dtype=bool)
        for obs in self.obstacles:
            if obs.net is not None and obs.net == net:
                continue
            req = self.rules(cls, net, obs)
            if req is None:
                continue
            thr = req + radius + self.margin
            if obs.kind == "edge" and isinstance(obs.shape, Outline):
                m = obs.dist < thr
                for l in (0, 1):
                    blk[l] |= m
                continue
            m = obs.dist < thr
            for l in obs.layers:
                blk[l][obs.slc] |= m
        return blk

    def _inside(self, obs, shrink=0.02):
        m = np.zeros((self.ny, self.nx), dtype=bool)
        m[obs.slc] = obs.dist <= -shrink
        return m

    # -- routing -----------------------------------------------------------------
    def route_net(self, net, cls, width, via_diam, via_drill, layer_cost=(1.0, 1.4),
                  via_cost=12.0, layers=(0, 1)):
        """Connect every copper obstacle tagged with ``net`` into one tree."""
        own = [o for o in self.obstacles if o.net == net and o.kind == "copper"]
        if len(own) < 2:
            return
        hw = width / 2.0
        blk = self._blocked(net, cls, hw)
        vblk = self._blocked(net, cls, via_diam / 2.0)
        via_ok = ~(vblk[0] | vblk[1])
        for l in (0, 1):
            if l not in layers:
                blk[l][:] = True

        # Union-find over the net's existing copper (pads + pre-routed stubs).
        parent = list(range(len(own)))

        def find(i):
            while parent[i] != i:
                parent[i] = parent[parent[i]]
                i = parent[i]
            return i

        insides = []
        for o in own:
            insides.append(self._inside(o))
        for i in range(len(own)):
            for j in range(i + 1, len(own)):
                common = set(own[i].layers) & set(own[j].layers)
                if common and (insides[i] & insides[j]).any():
                    parent[find(i)] = find(j)

        groups = {}
        for i in range(len(own)):
            groups.setdefault(find(i), []).append(i)
        groups = list(groups.values())

        def cells_of(idx_list):
            s = np.zeros((2, self.ny, self.nx), dtype=bool)
            for i in idx_list:
                for l in own[i].layers:
                    s[l] |= insides[i]
            return s & ~blk

        tree = cells_of(groups[0])
        pending = groups[1:]
        while pending:
            targets = np.zeros((2, self.ny, self.nx), dtype=np.int32) - 1
            for gi, grp in enumerate(pending):
                t = cells_of(grp)
                targets[t] = gi
            path = self._dijkstra(tree, targets, blk, via_ok, layer_cost, via_cost)
            if path is None:
                raise RouteError(net, f"cannot route {net}: no path to {[own[i].tags for g in pending for i in g]}")
            gi = targets[path[-1]]
            self._emit(net, path, width, via_diam, via_drill)
            grp = pending.pop(gi)
            # Grow the tree with the new path and the reached group.
            # Only cells that are certainly inside the new copper may start
            # a later branch, or the branch would begin off the track.
            r = int(math.floor((hw - 0.05) / self.g))
            disk = [(dy, dx) for dy in range(-r, r + 1) for dx in range(-r, r + 1)
                    if math.hypot(dy, dx) * self.g <= hw - 0.05]
            for (l, iy, ix) in path:
                for dy, dx in disk:
                    jy, jx = iy + dy, ix + dx
                    if 0 <= jy < self.ny and 0 <= jx < self.nx and not blk[l, jy, jx]:
                        tree[l, jy, jx] = True
            tree |= cells_of(grp)

    def _dijkstra(self, sources, targets, blk, via_ok, layer_cost, via_cost):
        ny, nx = self.ny, self.nx
        INF = float("inf")
        dist = np.full((2, ny, nx), INF)
        prev = {}
        heap = []
        src = np.argwhere(sources)
        for l, iy, ix in src:
            dist[l, iy, ix] = 0.0
            heap.append((0.0, int(l), int(iy), int(ix)))
        heapq.heapify(heap)
        moves = [(-1, 0, 1.0), (1, 0, 1.0), (0, -1, 1.0), (0, 1, 1.0),
                 (-1, -1, 1.4142), (-1, 1, 1.4142), (1, -1, 1.4142), (1, 1, 1.4142)]
        while heap:
            d, l, iy, ix = heapq.heappop(heap)
            if d > dist[l, iy, ix]:
                continue
            if targets[l, iy, ix] >= 0 and not sources[l, iy, ix]:
                path = [(l, iy, ix)]
                while (l, iy, ix) in prev:
                    l, iy, ix = prev[(l, iy, ix)]
                    path.append((l, iy, ix))
                path.reverse()
                return path
            lc = layer_cost[l]
            for dy, dx, c in moves:
                jy, jx = iy + dy, ix + dx
                if jy < 0 or jx < 0 or jy >= ny or jx >= nx or blk[l, jy, jx]:
                    continue
                if dy and dx and (blk[l, iy + dy, ix] or blk[l, iy, ix + dx]):
                    continue
                nd = d + c * lc
                # Penalise direction changes a little to keep tracks straight.
                p = prev.get((l, iy, ix))
                if p is not None and p[0] == l and (iy - p[1], ix - p[2]) != (dy, dx):
                    nd += 0.6
                if nd < dist[l, jy, jx]:
                    dist[l, jy, jx] = nd
                    prev[(l, jy, jx)] = (l, iy, ix)
                    heapq.heappush(heap, (nd, l, jy, jx))
            if via_ok[iy, ix]:
                o = 1 - l
                if not blk[o, iy, ix]:
                    nd = d + via_cost
                    if nd < dist[o, iy, ix]:
                        dist[o, iy, ix] = nd
                        prev[(o, iy, ix)] = (l, iy, ix)
                        heapq.heappush(heap, (nd, o, iy, ix))
        return None

    def _emit(self, net, path, width, via_diam, via_drill):
        """Turn a cell path into straight segments and vias, and record them."""
        runs = []
        cur = [path[0]]
        for p in path[1:]:
            if p[0] != cur[-1][0]:
                runs.append(cur)
                self.add_via(net, self.xy(p[1], p[2]), via_diam, via_drill)
                cur = [p]
            else:
                cur.append(p)
        runs.append(cur)
        for run in runs:
            l = run[0][0]
            pts = [run[0]]
            for i in range(1, len(run) - 1):
                a, b, c = run[i - 1], run[i], run[i + 1]
                if (b[1] - a[1], b[2] - a[2]) != (c[1] - b[1], c[2] - b[2]):
                    pts.append(b)
            if len(run) > 1:
                pts.append(run[-1])
            for a, b in zip(pts, pts[1:]):
                self.add_track(net, l, self.xy(a[1], a[2]), self.xy(b[1], b[2]), width)

    def add_track(self, net, layer, a, b, width, cls=None, tags=()):
        if cls is None:
            cls = self._net_cls.get(net)
        self.tracks.append((net, layer, a, b, width))
        self.add(Obstacle(Stadium(a[0], a[1], b[0], b[1], width / 2.0), (layer,), net, cls,
                          tags=set(tags) | {"track"}))

    def add_via(self, net, p, diam, drill, cls=None):
        if cls is None:
            cls = self._net_cls.get(net)
        self.vias.append((net, p, diam, drill))
        self.add(Obstacle(Circle(p[0], p[1], diam / 2.0), (0, 1), net, cls, tags={"via"}))

    _net_cls = {}

    def set_net_classes(self, mapping):
        self._net_cls = dict(mapping)
