PATHS={}
MODES={}
CONTS={}
RINGS={}
# -*- coding: utf-8 -*-
"""分小段 v2（用户确认规则）：
1) 边线按 bulge 切成直线段/弧线段，确定各段端点；
2) 端点标高由相邻标高线（横截线）沿边线弧长内插；
3) 直线段不再细分，只保留两端点；
4) 弧线段再 10 等分，逐点算标高；
同标高点连成等高线。横截线=标高层 LINE+LWPOLYLINE，文字=该线标高标签。"""
import math
import ezdxf
import numpy as np
import matplotlib
matplotlib.use("Agg")
import matplotlib.pyplot as plt
from shapely.geometry import Polygon, LineString, Point

ROOT = r"H:/workbuddy 工作空间/2026-12-21-12-34-41/slope2su"
DXF = ROOT + "/out_test2_endpoint/input.dxf"
OUT = ROOT + "/out_test2_endpoint/所有面_分小段_v7.png"
OUT_PTS = ROOT + "/out_test2_endpoint/所有面_分小段_v7_点.png"
NARC = 10
# 分段标高线准入：两端必须分别落在坡面两条不同边线上（米），
# 排除坡内箭头引线及贴着同一条边线的非横截线
ANCHOR_TOL = 0.05
# 标高线中点距最近标高文字超过此值(m)，视为无直接标注，可由段内坡度标示反推
DIRECT_ELEV_TOL = 1.8

plt.rcParams["font.sans-serif"] = ["Microsoft YaHei", "SimHei", "Arial Unicode MS", "DejaVu Sans"]
plt.rcParams["axes.unicode_minus"] = False

doc = ezdxf.readfile(DXF)
msp = doc.modelspace()


def parse_z(t):
    t = t.strip()
    if t.startswith("%%P"):
        t = t[3:]
    try:
        return float(t)
    except ValueError:
        return None


def nearest_z(mid, texts):
    z, _d = nearest_z_dist(mid, texts)
    return z


def nearest_z_dist(mid, texts):
    z, best = None, 1e9
    for tx, ty, tz in texts:
        dd = math.dist(mid, (tx, ty))
        if dd < best:
            best, z = dd, tz
    return z, best


# 面：raw 顶点带 bulge
faces = []
for e in msp.query("LWPOLYLINE"):
    if "坡" not in e.dxf.layer or not e.closed:
        continue
    raw = [(float(q[0]) / 1000.0, float(q[1]) / 1000.0, float(q[2])) for q in e.get_points("xyb")]
    faces.append({"raw": raw, "poly": Polygon([(x, y) for x, y, _ in raw]).buffer(0)})

# 标高文字
texts = []
for e in msp:
    if e.dxftype() == "TEXT":
        z = parse_z(e.dxf.text)
        if z is not None:
            texts.append((e.dxf.insert.x / 1000.0, e.dxf.insert.y / 1000.0, z))

# 坡度标示（百分比文字 + 三角箭头）：给无直接标高标注的横截线反推标高用
import slope2su as _S
_grades = _S.parse_texts(doc)[1]
_arrows = _S.parse_arrows(doc)

# 标高层全部横截线
cross = []
for e in msp:
    if e.dxf.layer != "标高":
        continue
    if e.dxftype() == "LINE":
        a = (float(e.dxf.start.x) / 1000.0, float(e.dxf.start.y) / 1000.0)
        b = (float(e.dxf.end.x) / 1000.0, float(e.dxf.end.y) / 1000.0)
        if math.dist(a, b) > 0.5:
            cross.append((a, b))
    elif e.dxftype() == "LWPOLYLINE":
        pts = [(float(q[0]) / 1000.0, float(q[1]) / 1000.0) for q in e.get_points("xy")]
        if e.closed and len(pts) >= 4:
            continue
        if len(pts) >= 2 and math.dist(pts[0], pts[-1]) > 0.5:
            cross.append((pts[0], pts[-1]))
for e in msp.query("LWPOLYLINE"):
    if e.dxf.layer != "标高" or not e.closed:
        continue
    pts = [(float(q[0]) / 1000.0, float(q[1]) / 1000.0) for q in e.get_points("xy")]
    if len(pts) == 4:
        xs = [p[0] for p in pts]; ys = [p[1] for p in pts]
        a = ((min(xs) + max(xs)) / 2.0, min(ys))
        b = ((min(xs) + max(xs)) / 2.0, max(ys))
        mid = ((a[0] + b[0]) / 2.0, (a[1] + b[1]) / 2.0)
        if not any(math.dist(mid, ((x[0] + y[0]) / 2.0, (x[1] + y[1]) / 2.0)) < 3.0 for x, y in cross):
            cross.append((a, b))


def arc_points(a, b, bulge, step=0.05):
    """按 DXF bulge 定义展开圆弧：bulge = tan(圆心角/4)，故 theta = 4*atan(bulge)。

    2026-12-22 修正：原写法 theta=2*atan(bulge) 少了一半，半径算成约 2 倍、
    圆心偏移，扫角还可能取成长弧，导致弧形坡道与 CAD 底图严重错位（实测最大
    偏差 1908mm）。这里与 slope2su._expand_bulge、ezdxf.math.bulge_to_arc 同口径。
    """
    x1, y1 = a[0], a[1]; x2, y2 = b[0], b[1]
    dx, dy = x2 - x1, y2 - y1
    d = math.hypot(dx, dy)
    if d < 1e-12 or abs(bulge) < 1e-9:
        return [a]
    theta = 4.0 * math.atan(bulge)          # 完整圆心角（有符号，正=逆时针）
    R = d / (2.0 * math.sin(abs(theta) / 2.0))
    h = math.sqrt(max(0.0, R * R - (d / 2.0) ** 2))
    mx, my = (x1 + x2) / 2.0, (y1 + y2) / 2.0
    nx, ny = -dy / d, dx / d
    sign = 1.0 if bulge > 0 else -1.0
    cx, cy = mx + nx * h * sign, my + ny * h * sign
    a1 = math.atan2(y1 - cy, x1 - cx)
    arc_len = abs(R * theta)
    nseg = max(2, int(math.ceil(arc_len / step)))
    # 直接按 theta 扫角（含符号），不再用 atan2 差值补 2π，避免取成长弧
    return [(cx + R * math.cos(a1 + theta * k / nseg),
             cy + R * math.sin(a1 + theta * k / nseg)) for k in range(nseg + 1)]


def extend_to_boundary(ring, a, b):
    dx, dy = b[0] - a[0], b[1] - a[1]
    n = math.hypot(dx, dy)
    if n < 1e-9:
        return (a, b)
    dx, dy = dx / n, dy / n
    mx, my = (a[0] + b[0]) / 2.0, (a[1] + b[1]) / 2.0
    L = 400.0
    probe = LineString([(mx - L * dx, my - L * dy), (mx + L * dx, my + L * dy)])
    inter = probe.intersection(LineString(ring + [ring[0]]))
    pts = []
    if inter.is_empty:
        return (a, b)
    if hasattr(inter, "geoms"):
        for g in inter.geoms:
            if g.geom_type == "Point":
                pts.append((g.x, g.y))
            elif g.geom_type in ("LineString", "LinearRing"):
                pts.extend(list(g.coords))
    elif inter.geom_type == "Point":
        pts = [(inter.x, inter.y)]
    elif inter.geom_type in ("LineString", "LinearRing"):
        pts = list(inter.coords)
    if len(pts) < 2:
        return (a, b)
    ts = sorted(((px - mx) * dx + (py - my) * dy, px, py) for px, py in pts)
    return (ts[0][1], ts[0][2]), (ts[-1][1], ts[-1][2])


results = []
for fi, f in enumerate(faces):
    raw = f["raw"]; poly = f["poly"]
    n = len(raw)
    # 1) 展开边线为稠密点列（弧按小步展开），记录原始边的弧长区间与是否弧段
    exp, edge_of = [], []
    for i in range(n):
        a, b = raw[i], raw[(i + 1) % n]
        if abs(a[2]) < 1e-9:
            exp.append((a[0], a[1])); edge_of.append(i)
        else:
            for pt in arc_points(a, b, a[2])[:-1]:
                exp.append(pt); edge_of.append(i)
    if len(exp) < 3:
        RINGS[fi] = ([], [])
        results.append((fi, [], [], [], [], [])); continue
    ring = exp
    # 面内判定也要按真实展开弧（不能用 bulge 端点直连的弦多边形）
    poly = Polygon(ring).buffer(0)
    ringline = LineString(ring + [ring[0]])
    L = ringline.length
    cum = [0.0]
    for k in range(len(ring)):
        cum.append(cum[-1] + math.dist(ring[k], ring[(k + 1) % len(ring)]))
    edges = []
    for i in range(n):
        idxs = [k for k, e in enumerate(edge_of) if e == i]
        if not idxs:
            continue
        s0 = cum[idxs[0]]
        s1 = cum[idxs[-1] + 1] if idxs[-1] + 1 <= len(ring) else L
        edges.append({"s0": s0, "s1": s1, "arc": abs(raw[i][2]) >= 1e-9,
                      "p0": ring[idxs[0]], "p1": ring[(idxs[-1] + 1) % len(ring)]})

    # 每条原始边展开后的折线，用于判定端点落在哪条边线上
    edge_lines = {}
    for i in range(n):
        pts = [ring[k] for k in range(len(ring)) if edge_of[k] == i]
        nxt = [k for k in range(len(ring)) if edge_of[k] == (i + 1) % n]
        if pts and nxt:
            pts.append(ring[nxt[0]])
        if len(pts) >= 2:
            edge_lines[i] = LineString(pts)

    def edge_ids(p):
        return {i for i, ls in edge_lines.items() if ls.distance(Point(p)) <= ANCHOR_TOL}

    # 分段标高线必须两端分别落在两条不同边线上（角点可同时属于相邻两边），
    # 贴在同一条边上的短线（含沿边界的重复标高线）不作分段依据
    face_cross = []
    for (a, b) in cross:
        if ringline.distance(Point(a)) > ANCHOR_TOL or ringline.distance(Point(b)) > ANCHOR_TOL:
            continue
        ea, eb = edge_ids(a), edge_ids(b)
        if not any(i != j for i in ea for j in eb):
            continue
        face_cross.append((a, b))

    def at(s):
        s %= L
        for k in range(len(ring)):
            if cum[k] <= s <= cum[k + 1]:
                dd = cum[k + 1] - cum[k]
                frac = (s - cum[k]) / dd if dd > 1e-12 else 0.0
                return (ring[k][0] + frac * (ring[(k + 1) % len(ring)][0] - ring[k][0]),
                        ring[k][1] + frac * (ring[(k + 1) % len(ring)][1] - ring[k][1]))
        return ring[0]

    def path_kinds(sa, sb):
        d = (sb - sa) % L
        kinds = set()
        for ed in edges:
            a0, a1 = (ed["s0"] - sa) % L, (ed["s1"] - sa) % L
            if a1 < a0:
                a1 += L
            for shift in (0.0, -L):
                x0, x1 = max(a0 + shift, 0.0), min(a1 + shift, d)
                if x1 - x0 > 1e-6:
                    kinds.add("arc" if ed["arc"] else "line")
                    break
        return kinds


    def kinds_dir(sa, sb, dr):
        d = ((sb - sa) * dr) % L
        kinds = set()
        for j in range(101):
            s = (sa + dr * d * j / 100.0) % L
            for ed in edges:
                if ed["s0"] - 1e-6 <= s <= ed["s1"] + 1e-6:
                    kinds.add("arc" if ed["arc"] else "line")
                    break
        return kinds

    # 2) 标高线锚点：仅用两头搭边的横截线，标高由文字标签
    anchors = []
    for a, b in face_cross:
        mid = ((a[0] + b[0]) / 2.0, (a[1] + b[1]) / 2.0)
        if poly.distance(Point(mid)) > 3.0:
            continue
        p1, p2 = extend_to_boundary(ring, a, b)
        z, dz = nearest_z_dist(mid, texts)
        if z is None:
            continue
        s1, s2 = ringline.project(Point(p1)), ringline.project(Point(p2))
        anchors.append({"s": [s1, s2], "z": z, "p": [p1, p2], "mid": mid,
                        "direct": dz <= DIRECT_ELEV_TOL})
    uniq = []
    for an in anchors:
        # 只有整条线重合才算重复；内凹圆弧处两条同标高线一端相近但不是同一条线
        if any(abs(u["z"] - an["z"]) < 1e-6 and
               min(max(math.dist(u["p"][0], an["p"][0]),
                       math.dist(u["p"][1], an["p"][1])),
                   max(math.dist(u["p"][0], an["p"][1]),
                       math.dist(u["p"][1], an["p"][0]))) < 0.3
               for u in uniq):
            continue
        uniq.append(an)
    anchors = uniq
    if len(anchors) < 2:
        RINGS[fi] = (ring, anchors)
        results.append((fi, ring, edges, anchors, [], [])); continue

    # 3) 每条标高线拆成两个"锚点实例"(s,z)，沿边界顺序排成一圈
    inst = []
    for an in anchors:
        inst.append((an["s"][0], an["z"]))
        inst.append((an["s"][1], an["z"]))
    inst.sort(key=lambda t: t[0])

    # 4) 大段 = 相邻两条横截线之间；两条对应边线由横截线两端点确定（不走长路径）
    def short_dir(sa, sb):
        dp = (sb - sa) % L; dm = (sa - sb) % L
        return (1, dp) if dp <= dm else (-1, dm)

    def kinds_between(sa, sb):
        direction, d = short_dir(sa, sb)
        kinds = set()
        for j in range(101):
            s = (sa + direction * d * j / 100.0) % L
            for ed in edges:
                if ed["s0"] - 1e-6 <= s <= ed["s1"] + 1e-6:
                    kinds.add("arc" if ed["arc"] else "line")
                    break
        return kinds

    inst = []
    for ai, an in enumerate(anchors):
        inst.append((an["s"][0], an["z"], ai))
        inst.append((an["s"][1], an["z"], ai))
    inst.sort()
    ends = {}
    for s, z, ai in inst:
        ends.setdefault(ai, []).append((s, z))
    for ai in ends:
        ends[ai].sort()
    order = sorted(range(len(anchors)), key=lambda ai: ends[ai][0][0])

    # 坡度标示反推：大段一端有直接标高文字、另一端没有，且段内有坡度百分比+箭头，
    # 由已知端按 坡度×(沿上坡方向距离) 反推无标注端标高（"上"/默认箭头指向即上坡）
    for ai, aj in zip(order, order[1:]):
        ua, ub = anchors[ai], anchors[aj]
        if ua["direct"] == ub["direct"]:
            continue
        ka, na = (ua, ub) if ua["direct"] else (ub, ua)
        m0, m1 = ka["mid"], na["mid"]
        vx, vy = m1[0] - m0[0], m1[1] - m0[1]
        seg_len = math.hypot(vx, vy)
        if seg_len < 0.5:
            continue
        gp_list = [(g, (g["x"] / 1000.0, g["y"] / 1000.0))
                   for g in _grades]
        for g, gp in gp_list:
            if not poly.contains(Point(gp)):
                continue
            ar = [a for a in _arrows
                  if poly.contains(Point(a["apex"][0] / 1000.0, a["apex"][1] / 1000.0))]
            if not ar:
                continue
            ar.sort(key=lambda a: math.dist((a["apex"][0] / 1000.0,
                                             a["apex"][1] / 1000.0), gp))
            t = ((gp[0] - m0[0]) * vx + (gp[1] - m0[1]) * vy) / (seg_len * seg_len)
            perp = abs((gp[0] - m0[0]) * vy - (gp[1] - m0[1]) * vx) / seg_len
            if not (-0.1 <= t <= 1.1 and perp <= 2.0):
                continue
            dx, dy = ar[0]["dir"]
            nd = math.hypot(dx, dy)
            if nd < 1e-9:
                continue
            sign = -1.0 if "下" in g["text"] else 1.0
            ux, uy = sign * dx / nd, sign * dy / nd
            na["z"] = ka["z"] + g["g"] * ((m1[0] - m0[0]) * ux + (m1[1] - m0[1]) * uy)
            break
    # 反推改写了锚点标高，同步重建端点表供大段采样使用
    inst = []
    for ai, an in enumerate(anchors):
        inst.append((an["s"][0], an["z"], ai))
        inst.append((an["s"][1], an["z"], ai))
    inst.sort()
    ends = {}
    for s, z, ai in inst:
        ends.setdefault(ai, []).append((s, z))
    for ai in ends:
        ends[ai].sort()

    allpts = []
    segs = []
    if fi in (9, 12):
        print("DBG 面%02d 大段（横截线端点配对，短路径）:" % (fi + 1))
    for ai, aj in zip(order, order[1:]):
        za, zb = anchors[ai]["z"], anchors[aj]["z"]
        if abs(za - zb) < 1e-9:
            continue
        # 判别端点排列：四端点按 s 排序，中间两个是否分属两条标高线
        four = [(ends[ai][0][0], ai), (ends[ai][1][0], ai),
                (ends[aj][0][0], aj), (ends[aj][1][0], aj)]
        four.sort()
        separated = (four[1][1] != four[2][1])
        specs = []
        if separated:
            hi = ai if anchors[ai]["z"] > anchors[aj]["z"] else aj
            lo = aj if hi == ai else ai
            he, te = sorted(ends[hi]), sorted(ends[lo])
            specs = [(he[1][0], te[0][0], 1, he[1][1], te[0][1], "comp"),
                     (he[0][0], te[1][0], -1, he[0][1], te[1][1], "comp")]
        else:
            for (sa, za2), (sb, zb2) in [(ends[ai][0], ends[aj][0]), (ends[ai][1], ends[aj][1])]:
                zlo, zhi = min(za2, zb2), max(za2, zb2)
                if za2 <= zb2:
                    ss, ee = sa, sb
                else:
                    ss, ee = sb, sa
                direction, dd = short_dir(ss, ee)
                specs.append((ss, ee, direction, zlo, zhi, "base"))
        kinds = set()
        for (sa, sb, dr, zs, ze, mode) in specs:
            kinds |= kinds_dir(sa, sb, dr) if mode == "comp" else kinds_between(sa, sb)
        # 用户规则：两条边线中任一为混合线(弧+直线)，两侧同分30段
        if "arc" in kinds and "line" in kinds:
            nseg = 30
        elif "arc" in kinds:
            nseg = 10
        else:
            nseg = 1
        samples = []
        for (sa, sb, dr, zs, ze, mode) in specs:
            d = ((sb - sa) * dr) % L
            pts = []
            for j in range(nseg + 1):
                s = (sa + dr * d * j / float(nseg)) % L
                z = zs + (ze - zs) * j / float(nseg)
                px, py = at(s)
                pts.append((px, py, z))
                allpts.append((px, py, z, nseg))
            samples.append(pts)
            PATHS.setdefault(fi, []).append([(p[0], p[1]) for p in pts])
            MODES.setdefault(fi, []).append(mode)
        if len(samples) == 2:
            for pa, pb in zip(samples[0], samples[1]):
                if math.dist(pa[:2], pb[:2]) > 1e-6:
                    segs.append((pa[:2], pb[:2], pa[2]))
                    CONTS.setdefault(fi,[]).append((pa[:2],pb[:2],pa[2]))
    RINGS[fi]=(ring,anchors)
    results.append((fi, ring, edges, anchors, segs, allpts))


import matplotlib.pyplot as plt
fig,axes=plt.subplots(4,4,figsize=(22,20))
cmap=plt.cm.viridis
cols=["#1f77b4","#2ca02c","#ff7f0e","#9467bd","#8c564b","#17becf","#e377c2"]
for fi in range(len(results)):
    ax=axes.flat[fi]
    ring,anchors=RINGS[fi]
    ax.fill([q[0] for q in ring],[q[1] for q in ring],color="#eef3f7",zorder=0)
    ax.plot([q[0] for q in ring]+[ring[0][0]],[q[1] for q in ring]+[ring[0][1]],color="#111",lw=1.2,zorder=4)
    zs=[a["z"] for a in anchors]; zmin,zmax=(min(zs),max(zs)) if zs else (0,1)
    if zmax-zmin<1e-9: zmax=zmin+1
    # 段内小段等高线
    for pa,pb,z in CONTS.get(fi,[]):
        c=cmap((z-zmin)/(zmax-zmin))
        ax.plot([pa[0],pb[0]],[pa[1],pb[1]],color=c,lw=0.9,alpha=0.9,zorder=5)
    # 大段：按主方向排序锚点
    ss=list(anchors)
    if len(ss)>=2:
        X=np.array([[a["mid"][0],a["mid"][1]] for a in ss],float)
        try:
            _,_,vh=np.linalg.svd(X-X.mean(axis=0)); axd=vh[0]
        except Exception:
            axd=np.array([1.0,0.0])
        if axd[0]<0: axd=-axd
        ss.sort(key=lambda a:a["mid"][0]*axd[0]+a["mid"][1]*axd[1])
    # 标高线（大段边界）
    for an in ss:
        ax.plot([an["p"][0][0],an["p"][1][0]],[an["p"][0][1],an["p"][1][1]],color="#d62728",lw=2.4,zorder=6)
        ax.annotate("%g"%an["z"],an["mid"],xytext=(0,6),textcoords="offset points",color="#b30000",fontsize=8.5,fontweight="bold",ha="center",zorder=9,
                    bbox=dict(boxstyle="round,pad=0.1",fc="white",ec="#d62728",alpha=0.9))
    # 大段标注
    for k in range(len(ss)-1):
        c1,c2=ss[k]["mid"],ss[k+1]["mid"]
        lx,ly=(c1[0]+c2[0])/2.0,(c1[1]+c2[1])/2.0
        col=cols[k%len(cols)]
        ax.text(lx,ly,"段%d\n%g→%g"%(k+1,ss[k]["z"],ss[k+1]["z"]),fontsize=8,color=col,ha="center",va="center",fontweight="bold",zorder=10,
                bbox=dict(boxstyle="round,pad=0.18",fc="white",ec=col,alpha=0.92))
    xs=[p[0] for p in ring]; ys=[p[1] for p in ring]
    ax.set_xlim(min(xs)-3,max(xs)+3); ax.set_ylim(min(ys)-3,max(ys)+3)
    ax.set_title("面%02d %d线/%d段 等高线%d"%(fi+1,len(ss),max(0,len(ss)-1),len(CONTS.get(fi,[]))),fontsize=10)
    ax.set_aspect("equal"); ax.grid(alpha=0.12)
for j in range(len(results),16): axes.flat[j].axis("off")
fig.suptitle("test2.dwg 全部面——红=标高线(大段边界)，段号/标高=大段，彩色线=段内小段等高线",fontsize=15)
fig.tight_layout(rect=(0,0,1,0.96))
fig.savefig(r"H:/workbuddy 工作空间/2026-12-21-12-34-41/slope2su/out_test2_endpoint/所有面_大段+小段_v10.png",dpi=150)
print("V10 OK")
