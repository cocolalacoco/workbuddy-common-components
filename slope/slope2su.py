#!/usr/bin/env python
# -*- coding: utf-8 -*-
"""slope2su — 从 CAD 图纸的「含坡字图层」线条建模坡面并生成 SketchUp 模型。

用法：
    python slope2su.py C:/Users/user/Desktop/test.dwg
    python slope2su.py 图纸.dxf --out 输出目录

规则（2026-12-21 14:56 版，用户确认）：
    R1 建模对象：只取图层名含「坡」字的图层中的闭合线（本次图纸=「坡道」图层）。
       「0」图层的外层 PL 仅圈定范围，不建模；「标高」图层为等高线，不建模。
    R2 标高依据：标高文字 + 「标高」图层等高线；标注文字所在的等高线整条同标高。
    R3 等高线切割：用「标高」图层等高线把每个坡道闭合图形切成子面，
       子面顶点按到相邻等高线的距离插值定标高。
    R4 共线传播：无紧邻文字的等高线，从同竖线/横线的已知标高带继承标高
       （如图形 P03 右边界 x=22415 无文字，但同竖线其他段均为 z=1.0）。
    R5 坡度校验：有标高数字的图形，坡度文字（上 X%）只校验两端标高差/跨度是否≈坡度，不作为定标高依据。
    R6 共线优先：落在等高线上的顶点标高为硬约束，严格保留（相邻子面共线标高一致）。
       非共面折叠坡面三角化为平面三角形（锚点标高不改）；顶点密集曲线面才投影到最小二乘平面。
    R7 无标高数字的 S 形带状道路（如 P01）：低端标高假设为 0，用穿过图形的横截线分段，
       每段按坡内坡度×段长累计标高；末端无标注处按最末标高平推（不外推）。标记 assumed。

加工明示（不静默）：
    - 等高线切割、共线传播、坡度推算、共面投影均为几何加工，写入 model.json 的 processing 段与失真清单。
    - 坡度校验冲突时告警，不静默修改标高；右侧 0 图层三条 S 形道路仅参照，不建模。
"""

import argparse
import glob
import json
import math
import os
import re
import shutil
import subprocess
import sys
import tempfile
import time

try:
    import ezdxf
except ImportError:
    sys.exit("需要 ezdxf：pip install ezdxf")
try:
    import numpy as np
    from shapely.geometry import Polygon, LineString, Point
    from shapely.ops import split as shapely_split
except ImportError:
    sys.exit("需要 numpy / shapely：pip install numpy shapely")

# ---- 可配置约定 ----
UNIT_SCALE = 0.001          # 图纸单位 -> 米（mm）
FLAT_ELEV = 0.0             # 无标注图形的标高
TOL = 1.5                   # 坐标归并容差（图纸单位 mm）
TOL_ELEV_TEXT = 1800.0      # 标高文字归属等高线的最大距离（mm）
TOL_VERTEX_ON_LINE = 400.0  # 顶点视为落在等高线上的距离（mm）
SLOPE_LAYER_KEY = "坡"      # 建模图层关键字（图层名含此字）
CONTour_LAYER_NAME = "标高" # 等高线图层
ACCORE_GLOBS = [
    r"C:\Program Files\Autodesk\AutoCAD *\accoreconsole.exe",
    r"C:\Program Files (x86)\Autodesk\AutoCAD *\accoreconsole.exe",
]
SKETCHUP_GLOBS = [
    r"C:\Program Files\SketchUp\SketchUp 2021\SketchUp.exe",
]
OPEN_SKETCHUP = r"C:\Program Files\SketchUp\SketchUp 2021\SketchUp.exe"


# ---------- 1. DWG -> DXF ----------
def dwg_to_dxf(src, dst):
    if src.lower().endswith(".dxf"):
        shutil.copy2(src, dst)
        return dst
    exe = None
    for pat in ACCORE_GLOBS:
        hits = sorted(glob.glob(pat), reverse=True)
        if hits:
            exe = hits[0]
            break
    if not exe:
        raise RuntimeError("未找到 accoreconsole.exe，无法转换 DWG")
    tmp = tempfile.mkdtemp(prefix="slope2su_")
    local_dwg = os.path.join(tmp, "in.dwg")
    shutil.copy2(src, local_dwg)
    target = os.path.join(tmp, "out.dxf")
    scr = os.path.join(tmp, "dxfout.scr")
    with open(scr, "w", encoding="ascii", newline="\r\n") as f:
        f.write("FILEDIA\n0\nDXFOUT\n%s\n16\nQUIT\nY\n" % target.replace("\\", "/"))
    proc = subprocess.run([exe, "/i", local_dwg, "/s", scr],
                          capture_output=True, timeout=600)
    if not os.path.exists(target) or os.path.getsize(target) < 1024:
        raise RuntimeError("DWG->DXF 失败：" + (proc.stdout or b"").decode("utf-16le", "ignore")[-500:])
    shutil.copy2(target, dst)
    return dst


# ---------- 2. 解析 ----------
def _clean_text(t):
    return t.replace("%%P", "±").replace("%%p", "±").replace("%%%", "%").strip()


def _elev_from_text(t):
    s = _clean_text(t).replace("±", "")
    try:
        return float(s)
    except ValueError:
        return None


def _grade_from_text(t):
    t = _clean_text(t)
    m = re.search(r"上?\s*([\d.]+)\s*%", t)
    return float(m.group(1)) / 100.0 if m else None


def _dist_pt_seg(p, a, b):
    px, py = p
    ax, ay = a
    bx, by = b
    dx, dy = bx - ax, by - ay
    l2 = dx * dx + dy * dy
    if l2 == 0:
        return math.hypot(px - ax, py - ay)
    t = max(0.0, min(1.0, ((px - ax) * dx + (py - ay) * dy) / l2))
    return math.hypot(px - (ax + t * dx), py - (ay + t * dy))


def parse_texts(doc):
    """返回 (标高文字, 坡度文字:list[(v,x,y,text)]). 合并天正拆开的 '上'+'N%'。"""
    elevs, grades = [], []
    raw = []
    for e in doc.modelspace().query("TEXT"):
        p = e.dxf.insert
        raw.append({"text": _clean_text(e.dxf.text), "x": float(p.x), "y": float(p.y)})
    # 合并 "上" 与 "N%"
    merged, used = [], set()
    for i, t in enumerate(raw):
        if t["text"] != "上":
            continue
        for j, u in enumerate(raw):
            if j == i or j in used or not re.fullmatch(r"[\d.]+%", u["text"]):
                continue
            if abs(u["y"] - t["y"]) < 120 and 0 < u["x"] - t["x"] < 800:
                merged.append({"text": "上 " + u["text"], "x": t["x"], "y": t["y"]})
                used.add(i); used.add(j)
                break
    raw = [t for k, t in enumerate(raw) if k not in used] + merged
    for t in raw:
        v = _elev_from_text(t["text"])
        if v is not None:
            elevs.append({"v": v, "x": t["x"], "y": t["y"], "text": t["text"]})
        g = _grade_from_text(t["text"])
        if g is not None:
            grades.append({"g": g, "x": t["x"], "y": t["y"], "text": t["text"]})
    return elevs, grades


def parse_arrows(doc):
    """SOLID HATCH 三角箭头：返回 {"apex":(x,y), "dir":(dx,dy)}。"""
    arrows = []
    for e in doc.modelspace().query("HATCH"):
        if e.dxf.get("pattern_name", "") != "SOLID":
            continue
        for path in e.paths:
            try:
                pts = [(float(p[0]), float(p[1])) for p in path.vertices]
            except Exception:
                continue
            if len(pts) != 3:
                continue
            edges = [(i, j, math.dist(pts[i], pts[j]))
                     for i, j in ((0, 1), (1, 2), (2, 0))]
            i, j, _ = min(edges, key=lambda t: t[2])
            apex = next(k for k in (0, 1, 2) if k not in (i, j))
            mx = (pts[i][0] + pts[j][0]) / 2
            my = (pts[i][1] + pts[j][1]) / 2
            dx = pts[apex][0] - mx
            dy = pts[apex][1] - my
            arrows.append({"apex": pts[apex], "dir": (dx, dy)})
    return arrows


def parse_contours(doc, elev_texts):
    """「标高」图层线 -> 等高线 [(LineString, z, text, a, b)]。线标高语义：最近文字整条同高。"""
    segs = []
    for e in doc.modelspace().query("LWPOLYLINE"):
        if e.dxf.layer != CONTour_LAYER_NAME:
            continue
        pts = [(float(p[0]), float(p[1])) for p in e.get_points("xy")]
        if len(pts) >= 2:
            segs.append((pts[0], pts[-1]))
    for e in doc.modelspace().query("LINE"):
        if e.dxf.layer != CONTour_LAYER_NAME:
            continue
        segs.append(((float(e.dxf.start.x), float(e.dxf.start.y)),
                     (float(e.dxf.end.x), float(e.dxf.end.y))))
    # 第一遍：每条线先直接匹配标高文字（线标高语义）
    direct = []
    for a, b in segs:
        best = None
        for et in elev_texts:
            d = _dist_pt_seg((et["x"], et["y"]), a, b)
            if d <= TOL_ELEV_TEXT and (best is None or d < best[0]):
                best = (d, et)
        direct.append((a, b, best[1] if best else None, best[0] if best else None))

    # 第二遍：无文字的线，用「共线传播」继承标高。
    #   同一条竖线（x 相同）或横线（y 相同）上的等高线属同一标高带，
    #   如图形 P03 右边界 x=22415 无紧邻文字，但同竖线 P01/P02/P10/P16 右边界均为 z=1.0。
    TOL_COLINEAR = 60.0
    col_vals = {}  # ('V',xkey) / ('H',ykey) -> 标高
    for a, b, et, d in direct:
        if et is None:
            continue
        if abs(a[0] - b[0]) <= TOL_COLINEAR:      # 竖线
            key = ("V", round(((a[0] + b[0]) / 2) / TOL_COLINEAR))
        elif abs(a[1] - b[1]) <= TOL_COLINEAR:    # 横线
            key = ("H", round(((a[1] + b[1]) / 2) / TOL_COLINEAR))
        else:
            continue
        col_vals.setdefault(key, []).append(et["v"])

    out = []
    for a, b, et, d in direct:
        z = None
        src = None
        if et is not None:
            z, src = et["v"], et["text"]
        else:
            dx0, dy0 = abs(a[0] - b[0]), abs(a[1] - b[1])
            key = None
            if dx0 <= TOL_COLINEAR:
                key = ("V", round(((a[0] + b[0]) / 2) / TOL_COLINEAR))
            elif dy0 <= TOL_COLINEAR:
                key = ("H", round(((a[1] + b[1]) / 2) / TOL_COLINEAR))
            if key and key in col_vals:
                vals = col_vals[key]
                uniq = sorted(set(round(v, 3) for v in vals))
                if len(uniq) == 1:
                    z, src = uniq[0], "共线传播(标高带%s)" % (key[1] * TOL_COLINEAR)
                else:
                    # 同线多标高：取距离最近文字段所在值，否则不传播（避免误判）
                    z, src = None, None
        if z is None:
            continue
        dx, dy = b[0] - a[0], b[1] - a[1]
        L = math.hypot(dx, dy)
        if L == 0:
            continue
        # 沿单位方向延长 20mm；此前误用 dx*20，导致等高线被放大 20 倍，
        # 与无关图形大量相交，是统一分段锚点污染的根源。
        ux, uy = dx / L, dy / L
        A = (a[0] - ux * 20, a[1] - uy * 20)
        B = (b[0] + ux * 20, b[1] + uy * 20)
        out.append((LineString([A, B]), z, src, a, b))
    return out


def _expand_bulge(pts_b, sagitta=120.0, return_mask=False):
    """把 LWPOLYLINE 的 (x,y,bulge) 顶点展开成折线，恢复圆弧几何。

    bulge = tan(圆心角/4)；正=逆时针，负=顺时针。按弦高 sagitta(mm) 细分，
    使圆弧在 SKP 中以短直线段逼近（用户要求：边线圆弧不能丢）。

    return_mask=True 时额外返回 arc_edge：长度=展开边数，arc_edge[j]=True 表示
    展开环第 j 条边（out[j]→out[j+1]）来自 DXF 圆弧段，否则来自直线段。
    用户 2026-12-21 19:28 规则「曲线段按10均分、直线不用分」依赖此标记。
    """
    import math as _m
    out = []
    arc_edge = []
    n = len(pts_b)
    for i in range(n):
        cx, cy, bulge = pts_b[i]
        nx, ny, _ = pts_b[(i + 1) % n]
        start = len(out)
        out.append((cx, cy))
        if abs(bulge) < 1e-9:
            arc_edge.append(False)  # 顶点 i → 顶点 i+1 是直线
            continue
        # 圆心角与半径
        theta = 4.0 * _m.atan(abs(bulge))
        chord = _m.hypot(nx - cx, ny - cy)
        if chord < 1e-9 or theta < 1e-9:
            arc_edge.append(False)
            continue
        radius = chord / (2.0 * _m.sin(theta / 2.0))
        # 圆心：弦中点 ± 垂距
        mx, my = (cx + nx) / 2.0, (cy + ny) / 2.0
        h = _m.sqrt(max(radius * radius - (chord / 2.0) ** 2, 0.0))
        ux, uy = (nx - cx) / chord, (ny - cy) / chord
        px, py = -uy, ux  # 左法向
        # bulge>0 逆时针 → 圆心在弦左侧；<0 顺时针 → 右侧
        side = 1.0 if bulge > 0 else -1.0
        ox, oy = mx + side * h * px, my + side * h * py
        a0 = _m.atan2(cy - oy, cx - ox)
        a1 = _m.atan2(ny - oy, nx - ox)
        # 沿正确方向扫过 theta
        if bulge > 0:
            while a1 <= a0:
                a1 += 2 * _m.pi
        else:
            while a1 >= a0:
                a1 -= 2 * _m.pi
        steps = max(2, int(abs(theta) / 0.12) + 1)  # 每段≤约7°
        for k in range(1, steps):
            a = a0 + (a1 - a0) * k / steps
            out.append((ox + radius * _m.cos(a), oy + radius * _m.sin(a)))
        arc_edge.extend([True] * (len(out) - start))  # 圆弧段含末点到下一顶点
    if return_mask:
        return out, arc_edge
    return out


def _propagate_arc_mask(ring, src_poly, src_mask, tol=1.0):
    """把原始展开环的圆弧标记传递到切割后的 ring。

    切割后的 ring 含原始点（匹配得到）与标高线交点（新点，落在直线段）。
    做法：对 ring 每条边取中点，找其在原始展开环上最近的边，继承该边标记。
    src_mask 全 False 时直接返回，避免 2118 点大图形 O(n²) 计算。
    """
    out = [False] * len(ring)
    if not src_mask or not any(src_mask) or len(src_mask) != len(src_poly):
        return out
    from shapely.geometry import LineString, Point
    n0 = len(src_poly)
    segs = [LineString([src_poly[j], src_poly[(j + 1) % n0]]) for j in range(n0)]
    n = len(ring)
    for i in range(n):
        a, b = ring[i], ring[(i + 1) % n]
        mid = Point((a[0] + b[0]) / 2.0, (a[1] + b[1]) / 2.0)
        best, bd = None, 1e18
        for j, sg in enumerate(segs):
            d = mid.distance(sg)
            if d < bd:
                bd, best = d, j
        if best is not None and bd < tol:
            out[i] = bool(src_mask[best])
    return out


def parse_slope_polygons(doc):
    """只取图层名含「坡」字的闭合 LWPOLYLINE（建模对象）。

    展开 bulge 圆弧（用户要求保留圆弧）：poly 为细分后的折线段，
    nverts_raw 为原始顶点数（供 10 顶点 L 形折叠判定用）。
    """
    polys = []
    for e in doc.modelspace().query("LWPOLYLINE"):
        if SLOPE_LAYER_KEY not in e.dxf.layer or not e.closed:
            continue
        pts_b = [(float(p[0]), float(p[1]), float(p[2])) for p in e.get_points("xyb")]
        if len(pts_b) < 4:
            continue
        pts, amask = _expand_bulge(pts_b, return_mask=True)
        xs = [p[0] for p in pts]; ys = [p[1] for p in pts]
        nbulge = sum(1 for p in pts_b if abs(p[2]) > 1e-9)
        polys.append({"layer": e.dxf.layer, "poly": pts, "nverts": len(pts),
                      "arc_edge": amask, "nverts_raw": len(pts_b), "nbulge": nbulge,
                      "raw": pts_b,
                      "x0": min(xs), "x1": max(xs), "y0": min(ys), "y1": max(ys)})
    polys.sort(key=lambda r: (-r["y1"], r["x0"]))
    return polys


# ---------- 3. 建模 ----------
def _coplanar_dev(pts3):
    """返回点集相对最小二乘平面的最大偏离（mm）。仅用于判定是否需要三角化。"""
    P = np.array(pts3, float)
    if len(P) < 4:
        return 0.0
    c = P.mean(0)
    try:
        _, _, vh = np.linalg.svd(P - c)
        nrm = vh[-1]
    except Exception:
        return 0.0
    if abs(nrm[2]) < 1e-9:
        return 0.0
    return max(abs(nrm[0] * (p[0] - c[0]) + nrm[1] * (p[1] - c[1]) +
                   nrm[2] * (p[2] - c[2])) for p in P) * 1000.0


def _project_to_plane(pts3):
    """把点集投影到最小二乘平面，返回投影后 z 列表（用于顶点密集的平滑曲面）。"""
    P = np.array(pts3, float)
    if len(P) < 4:
        return [p[2] for p in pts3]
    c = P.mean(0)
    try:
        _, _, vh = np.linalg.svd(P - c)
        nrm = vh[-1]
    except Exception:
        return [p[2] for p in pts3]
    if abs(nrm[2]) < 1e-9:
        return [p[2] for p in pts3]
    return [c[2] - (nrm[0] * (p[0] - c[0]) + nrm[1] * (p[1] - c[1])) / nrm[2] for p in P]


def _triangulate_ring(ring):
    """把 2D 环三角化，返回三角形顶点索引列表 [[i,j,k], ...]（mapbox_earcut），
    自动过滤掉面积≈0 的退化三角形（否则 SketchUp add_face 报 Points are not planar）。"""
    import mapbox_earcut as ec
    verts = np.array([(x, y) for x, y in ring], dtype=np.float64)
    ends = np.array([len(ring)], dtype=np.uint32)
    tri = ec.triangulate_float64(verts, ends).reshape(-1, 3)
    out = []
    for t in tri:
        i, j, k = map(int, t)
        a, b, c = verts[i], verts[j], verts[k]
        area = abs((b[0] - a[0]) * (c[1] - a[1]) - (b[1] - a[1]) * (c[0] - a[0])) / 2
        if area > 1e-4:  # 过滤退化三角形
            out.append([i, j, k])
    return out


def _ruled_surface(ring, pts3, zs, n_rows=24, cap_contours=None):
    """左右边线「相同标高连线」→ 平滑直纹面（用户 2026-12-21 18:00 明确规则）。

    原理：把闭合环按顶点标高拆成左右两条边界链；在两条链上分别找到相同标高的点，
    水平连接成等高线；相邻等高线之间用四边形带（切为两个三角面）铺成曲面。
    这样每个横截面都是水平等高线，视觉上是一张平滑曲面，而非 earcut 从一点放射
    出的三角扇面（用户标注「这里不应该是折面」）。

    环的结构：闭合环上恰好有 2 条标高不同的「斜边」(low->high 与 high->low)，
    以及 2 条「等高边」(low 边 / high 边)。我们取两条斜边作为左右边界链，
    其间按相同标高配点。

    返回 (faces, note)：faces = [[[x,y,z], ...], ...]，每项一个共面三角面。
    """
    n = len(ring)
    zlo, zhi = min(zs), max(zs)
    if zhi - zlo < 1e-6:
        return None, "等高相同，无需放样"
    tol = 0.02
    lo = [i for i, z in enumerate(zs) if z <= zlo + tol]
    hi = [i for i, z in enumerate(zs) if z >= zhi - tol]

    # 找两条从 lo 到 hi 的边界链（环上两段单调过渡）
    def chain(start, end, step):
        seq = [start]
        cur = start
        for _ in range(n):
            if cur == end:
                break
            cur = (cur + step) % n
            seq.append(cur)
        return seq

    chains = []
    for a in lo:
        for b in hi:
            for step in (1, -1):
                c = chain(a, b, step)
                if len(c) < 2 or len(c) > n:
                    continue
                zs_c = [zs[i] for i in c]
                # 单调性：从 zlo 单调升到 zhi（允许等高平台）
                mono = all(zs_c[k + 1] >= zs_c[k] - 1e-6 for k in range(len(zs_c) - 1))
                if mono and zs_c[0] <= zlo + tol and zs_c[-1] >= zhi - tol:
                    chains.append(c)
    # 去重：按顶点集合指纹
    uniq = {}
    for c in chains:
        key = tuple(sorted(c))
        if key not in uniq or len(c) < len(uniq[key]):
            uniq[key] = c
    chains = list(uniq.values())
    if len(chains) < 2:
        return None, "未找到两条单调边界链（%d 条），退回三角化" % len(chains)
    # 选两条最不同的链（长度和/或顶点差异最大）
    best = None
    for i in range(len(chains)):
        for j in range(i + 1, len(chains)):
            c1, c2 = chains[i], chains[j]
            if set(c1) & set(c2):
                continue  # 两条链不应共享内部顶点
            score = len(c1) + len(c2)
            if best is None or score > best[0]:
                best = (score, c1, c2)
    if best is None:
        return None, "两条边界链重叠，退回三角化"
    _, c1, c2 = best

    def interp_chain(c, z):
        """沿链 c 按 z 线性插值求 3D 点。链顶点 z 单调（升或降）。"""
        for k in range(len(c) - 1):
            i, j = c[k], c[k + 1]
            za, zb = zs[i], zs[j]
            if abs(zb - za) < 1e-9:
                if abs(za - z) < 1e-6:
                    return pts3[i]
                continue
            if (za - 1e-6 <= z <= zb + 1e-6) or (zb - 1e-6 <= z <= za + 1e-6):
                t = (z - za) / (zb - za)
                t = max(0.0, min(1.0, t))
                return [pts3[i][d] + t * (pts3[j][d] - pts3[i][d]) for d in range(3)]
        return None

    # 采样标高：均匀 + 链上所有锚点标高（保证圈点/圆弧点落在等高线上）
    levels = set()
    for k in range(n_rows + 1):
        levels.add(round(zlo + (zhi - zlo) * k / n_rows, 6))
    for z in zs:
        levels.add(round(z, 6))
    rows = []
    for z in sorted(levels):
        p1 = interp_chain(c1, z)
        p2 = interp_chain(c2, z)
        if p1 is None or p2 is None:
            continue
        # 同一标高的两点若重合（在 lo/hi 端点汇合）则只取一个
        rows.append((z, p1, p2))

    # 帽边吸附：帽边（lo/hi 水平边）若对应一条标高线 contour，强制用该 contour
    # 的两个端点，使相邻子块在公共切割边上采样点完全一致（消除楔形裂缝）。
    if cap_contours:
        import math as _m2
        for zcap, (ca, cb) in cap_contours.items():
            A = [ca[0] * UNIT_SCALE, ca[1] * UNIT_SCALE, zcap]
            B = [cb[0] * UNIT_SCALE, cb[1] * UNIT_SCALE, zcap]
            for k, (z, p1, p2) in enumerate(rows):
                if abs(z - zcap) > 0.02:
                    continue
                d_same = _m2.dist(A, p1) + _m2.dist(B, p2)
                d_swap = _m2.dist(A, p2) + _m2.dist(B, p1)
                rows[k] = (z, A, B) if d_same <= d_swap else (z, B, A)

    faces = []
    for k in range(len(rows) - 1):
        z0, a0, b0 = rows[k]
        z1, a1, b1 = rows[k + 1]
        # 四边形带 a0-a1-b1-b0，切两个三角面（保证共面）
        for tri in ((a0, a1, b1), (a0, b1, b0)):
            # 过滤退化（面积≈0）
            ax, ay, az = tri[0]; bx, by, bz = tri[1]; cx, cy, cz = tri[2]
            area = abs((bx - ax) * (cy - ay) - (by - ay) * (cx - ax)) / 2
            if area > 1e-4:
                faces.append([list(tri[0]), list(tri[1]), list(tri[2])])
    note = ("左右边线按相同标高 %d 条水平等高线连接成直纹曲面（%d 个三角面），"
            "圈点标高固定、边线圆弧点落在等高线上，非 earcut 放射折面；"
            "SU 中合并为一组并平滑内部边以呈现连续曲面" %
            (len(rows), len(faces)))
    return faces, note


def _merge_faces(faces):
    """把三角面列表合并为 (去重顶点列表, 面索引列表)。坐标 round 到 6 位去重。"""
    pts, index, faces_idx = [], {}, []
    for f in faces:
        ids = []
        for p in f:
            key = tuple(round(v, 6) for v in p)
            if key not in index:
                index[key] = len(pts)
                pts.append(list(p))
            ids.append(index[key])
        if len(set(ids)) == 3:
            faces_idx.append(ids)
    return pts, faces_idx


def _contour_lines(ring, pts3, zs, cap_contours=None, nseg=10,
                   anchor_elevs=None, arc_edge=None, max_levels=None):
    """按用户 2026-12-21 19:28 规则生成等高线边线（供 SU From Contours 放样）。

    规则（最新更正）：
      1) 确定标高（标高线与边线交点=圈点，标高硬约束）必取；
      2) 边线为【曲线段】时，沿弧长按 nseg(=10) 均分，内插每段端点标高；
         边线为【直线段】时不分段——两端确定标高即可，SU 在两条等高线间
         自然生成平面（用户明确「直线不用分」）；
      3) 对每个标高，水平面与闭合边线求交，同标高点连成等高线。

    arc_edge[j]=True 表示展开环第 j 条边来自 DXF 圆弧段（曲线段）。
    """
    import math as _m
    n = len(ring)
    zlo, zhi = min(zs), max(zs)
    if zhi - zlo < 1e-6:
        return None, "该块为等高面（z=%.3f），无需放样" % zlo

    # 1) 确定标高：锚点（标高线值）落在 [zlo, zhi] 内的排序去重（硬约束）
    anchors = []
    for z in (anchor_elevs or []):
        try:
            zf = float(z)
        except (TypeError, ValueError):
            continue
        if zlo - 1e-6 <= zf <= zhi + 1e-6:
            anchors.append(round(zf, 6))
    anchors = sorted(set(anchors))

    # 2) 标高级别（用户 2026-12-21 19:54 明确）：
    #    等高线级别 = 边界上所有点的真实标高（_vertex_z/_folded_vertex_z
    #    已按线段长度比值内插得到），不再另算均分级别。这样等高线端点标高
    #    与边界点标高一致（如图标注的 2.6724 / 3.4335）。
    #    确定标高（锚点）必取。
    levels = set(round(float(z), 6) for z in zs)
    levels.update(round(float(a), 6) for a in (anchor_elevs or [])
                  if zlo - 1e-6 <= float(a) <= zhi + 1e-6)
    if len(levels) < 2:
        levels.update((round(zlo, 6), round(zhi, 6)))
    levels = sorted(levels)
    n_arc = sum(1 for v in (arc_edge or []) if v)
    # 坡度推算面边界点极密（上千），等高线全取会拖垮 SU 放样；
    # 超上限时按标高均匀抽样降级，锚点强制保留。实测面不传 max_levels。
    if max_levels and len(levels) > max_levels:
        keep = set(round(float(a), 6) for a in (anchor_elevs or []))
        pool = [z for z in levels if z not in keep]
        idx = set(int(round(k * (len(pool) - 1) / (max_levels - len(keep) - 1)))
                  for k in range(max(0, max_levels - len(keep)))) if pool else set()
        levels = sorted(keep | {pool[i] for i in idx if 0 <= i < len(pool)})

    # 3) 水平面 z 与闭合边线求交 → 按环参数排序 → 相邻配对成等高线
    contours = []
    for z in levels:
        hits = []
        for i in range(n):
            j = (i + 1) % n
            za, zb = zs[i], zs[j]
            if abs(za - z) < 1e-6 and abs(zb - z) < 1e-6:
                # 等高边：整条边都在该标高，单独作为一条等高线
                if _m.dist(pts3[i], pts3[j]) > 1e-6:
                    contours.append([list(pts3[i]), list(pts3[j])])
                continue
            # 半开区间避免顶点重复计数；极值点产生两个相邻同参命中（配对后长度≈0，过滤）
            if (za < z <= zb) or (zb < z <= za):
                t = (z - za) / (zb - za)
                t = max(0.0, min(1.0, t))
                p = [pts3[i][d] + t * (pts3[j][d] - pts3[i][d]) for d in range(3)]
                hits.append((i + t, p))
        hits.sort(key=lambda h: h[0])
        for k in range(0, len(hits) - 1, 2):
            p1, p2 = hits[k][1], hits[k + 1][1]
            if _m.dist(p1, p2) < 1e-6:
                continue
            contours.append([list(p1), list(p2)])

    # 4) 帽边吸附：公共切割边两侧端点严格一致（消除裂缝）
    if cap_contours:
        for zcap, (ca, cb) in cap_contours.items():
            A = [ca[0] * UNIT_SCALE, ca[1] * UNIT_SCALE, zcap]
            B = [cb[0] * UNIT_SCALE, cb[1] * UNIT_SCALE, zcap]
            cands = [c for c in contours if abs(c[0][2] - zcap) < 0.02 and len(c) >= 2]
            if not cands:
                continue
            best = min(cands, key=lambda c: min(
                _m.dist(c[0], A) + _m.dist(c[-1], B),
                _m.dist(c[0], B) + _m.dist(c[-1], A)))
            d_same = _m.dist(best[0], A) + _m.dist(best[-1], B)
            d_swap = _m.dist(best[0], B) + _m.dist(best[-1], A)
            best[0], best[-1] = (list(A), list(B)) if d_same <= d_swap else (list(B), list(A))

    note = ("确定标高 %s 必取；%d段曲线段沿弧长均分%d段、直线段不分；"
            "同标高点连成 %d 条等高线，交 SU 原生「根据等高线创建」放样 TIN（z %.3f~%.3f）" %
            ("/".join("%.2f" % a1 for a1 in anchors), n_arc, nseg, len(contours), zlo, zhi))
    return contours, note

def _serpentine_abcd_contours(r, doc, z0=5.0, z1=10.0, nseg=10):
    """用户 2026-12-21 规则：上边线 A→B 弧段 nseg 均分、下边线 C→D 弧段 nseg 均分，
    对应点连成横截线，整条同标高 z0→z1，直接作为等高线交 SU 放样。

    A/C 为起点端横截线与上/下边线交点（y 大者为 A），B/D 为终点端横截线交点。
    沿闭合环取 A→B、C→D 两段，按弧长等分 t=k/nseg 取点配对。
    """
    if doc is None:
        return None, "无 doc，无法定位 A/B/C/D"
    ring = r["poly"]  # mm
    n = len(ring)
    pg = Polygon(ring).buffer(0)
    raw = []
    for e in doc.modelspace().query("LINE"):
        if e.dxf.layer != CONTour_LAYER_NAME:
            continue
        raw.append(((float(e.dxf.start.x), float(e.dxf.start.y)),
                    (float(e.dxf.end.x), float(e.dxf.end.y))))
    cand = []
    pg_buf = pg.buffer(60.0)  # 首尾横截线端点贴边（距边界 0.7~28mm），需容差纳入
    for a, b in raw:
        if not (1500 <= math.dist(a, b) <= 5000):
            continue
        if not pg_buf.intersects(LineString([a, b])):
            continue
        cand.append((a, b))
    if len(cand) < 2:
        return None, "穿过图形的标高横截线不足 2 条（%d），无法定位 A/B/C/D" % len(cand)
    cand.sort(key=lambda ab: min(ab[0][0], ab[1][0]))
    start_line, end_line = cand[0], cand[-1]

    def nearest_idx(pt):
        return min(range(n), key=lambda i: math.dist(ring[i], pt))

    s_pair = sorted(start_line, key=lambda p: -p[1])  # [上, 下]
    e_pair = sorted(end_line, key=lambda p: -p[1])
    A, C = nearest_idx(s_pair[0]), nearest_idx(s_pair[1])
    B, D = nearest_idx(e_pair[0]), nearest_idx(e_pair[1])

    def path(ia, ib, skip):
        res, i = [], ia
        while i != ib:
            res.append(i)
            i = (i + 1) % n
            if i in skip or len(res) > n:
                return None
        res.append(ib)
        return res

    up = path(A, B, {C, D})
    if up is None:
        up = path(B, A, {C, D})
        up = up[::-1] if up else None
    dn = path(C, D, {A, B})
    if dn is None:
        dn = path(D, C, {A, B})
        dn = dn[::-1] if dn else None
    if not up or not dn:
        return None, "无法沿环分离 A→B / C→D 两段"

    UP = [ring[i] for i in up]
    DN = [ring[i] for i in dn]

    def cum(P):
        c = [0.0]
        for a, b in zip(P, P[1:]):
            c.append(c[-1] + math.dist(a, b))
        return c

    def sample(P, c, t):
        L = c[-1] * t
        for i in range(len(c) - 1):
            if c[i] <= L <= c[i + 1]:
                f = (L - c[i]) / (c[i + 1] - c[i]) if c[i + 1] > c[i] else 0.0
                return (P[i][0] + f * (P[i + 1][0] - P[i][0]),
                        P[i][1] + f * (P[i + 1][1] - P[i][1]))
        return P[-1]

    cu, cl = cum(UP), cum(DN)
    contours = []
    for k in range(nseg + 1):
        t = k / nseg
        a = sample(UP, cu, t)
        b = sample(DN, cl, t)
        z = z0 + (z1 - z0) * t
        contours.append([[a[0] * UNIT_SCALE, a[1] * UNIT_SCALE, z],
                         [b[0] * UNIT_SCALE, b[1] * UNIT_SCALE, z]])
    note = ("上边线 A→B 弧段 %.2fm、下边线 C→D 弧段 %.2fm 各 %d 均分，"
            "配对成 %d 条横截线（整条同标高 %.1f→%.1f，每段 (%.1f-%.1f)/%d=%.3f），"
            "交 SU 原生「根据等高线创建」放样 TIN" %
            (cu[-1] * UNIT_SCALE, cl[-1] * UNIT_SCALE, nseg, nseg + 1,
             z0, z1, z1, z0, nseg, (z1 - z0) / nseg))
    return contours, note


def _arcseg10_contours(r, doc, nseg=10):
    """用户 2026-12-21 21:32 规则：最下面这条 6 段弧 S 形道路。

    图上共 6 条横截线：起点端帽（图上文字标高 1）+ 5 条标高图层横截线
    （2/3/4/6/10）。相邻横截线之间沿各自边线弧长 nseg 等分，配对成横截线，
    整条同标高，直接交 SU「根据等高线创建」放样。端点必须由展开边线弧长取点
    （不能直线连接端点，否则右上段溢出边界）。
    """
    if doc is None:
        return None, "无 doc，无法读取弧段"
    tgt = None
    for e in doc.modelspace().query("LWPOLYLINE"):
        pts_b = e.get_points("xyb")
        if len(pts_b) != 10 or '坡' not in e.dxf.layer:
            continue
        if sum(abs(p[2]) > 1e-9 for p in pts_b) != 6:
            continue
        if min(p[1] for p in pts_b) / 1000.0 >= 80:  # 最下面那条 y74.9~105.4
            continue
        tgt = e
        break
    if tgt is None:
        return None, "未找到最下面 10 顶点 6 段弧的 S 形道路"
    from ezdxf.path import make_path
    bd = [(float(q[0]) / 1000.0, float(q[1]) / 1000.0)
          for q in make_path(tgt).flattening(0.5)]  # 米
    P = [(float(p[0]) / 1000.0, float(p[1]) / 1000.0) for p in tgt.get_points("xyb")]
    idx = [min(range(len(bd)), key=lambda i: math.dist(p, bd[i])) for p in P]
    UP = list(reversed(bd[idx[5]:idx[9] + 1]))  # P9 -> P5 上边线
    DN = bd[idx[0]:idx[4] + 1]                  # P0 -> P4 下边线

    def cum(Pt):
        c = [0.0]
        for a, b in zip(Pt, Pt[1:]):
            c.append(c[-1] + math.dist(a, b))
        return c

    cu, cd = cum(UP), cum(DN)

    def proj(Pt, c, q):
        best = (1e18, 0.0)
        for i, p0 in enumerate(Pt):
            dd = math.dist(p0, q)
            if dd < best[0]:
                best = (dd, c[i])
        return best

    def sample(Pt, c, s):
        for i in range(len(c) - 1):
            if c[i] <= s <= c[i + 1]:
                f = (s - c[i]) / (c[i + 1] - c[i]) if c[i + 1] > c[i] else 0.0
                return (Pt[i][0] + f * (Pt[i + 1][0] - Pt[i][0]),
                        Pt[i][1] + f * (Pt[i + 1][1] - Pt[i][1]))
        return Pt[-1]

    def near(q):
        return min(math.dist(q, p) for p in bd)

    raw = []
    for e in doc.modelspace().query("LINE"):
        if e.dxf.layer != CONTour_LAYER_NAME:
            continue
        a = (float(e.dxf.start.x) / 1000.0, float(e.dxf.start.y) / 1000.0)
        b = (float(e.dxf.end.x) / 1000.0, float(e.dxf.end.y) / 1000.0)
        if not (2.5 <= math.dist(a, b) <= 3.5):
            continue
        if near(a) < 1.5 and near(b) < 1.5:
            up, lo = (a, b) if a[1] > b[1] else (b, a)
            raw.append(((up[0] + lo[0]) / 2.0, up, lo))
    raw.sort(key=lambda t: t[0])

    texts = []
    for e in doc.modelspace():
        t = e.dxf.text if e.dxftype() == "TEXT" else None
        if t is None or not t.strip().replace(".", "").isdigit():
            continue
        texts.append((float(e.dxf.insert.x) / 1000.0,
                      float(e.dxf.insert.y) / 1000.0, float(t)))

    def nearest_z(mid, maxd):
        best = None
        for x, y, z in texts:
            dd = math.dist((x, y), mid)
            if dd < maxd and (best is None or dd < best[0]):
                best = (dd, z)
        return best[1] if best else None

    X = []
    cap_up, cap_lo = P[9], P[0]  # 起点端帽上/下端点
    cap_mid = ((cap_up[0] + cap_lo[0]) / 2.0, (cap_up[1] + cap_lo[1]) / 2.0)
    zcap = nearest_z(cap_mid, 3.0)
    if zcap is None:
        return None, "起点端帽附近未找到标高文字"
    X.append((cap_up, cap_lo, zcap))
    for cx, up, lo in raw:
        z = nearest_z(((up[0] + lo[0]) / 2.0, (up[1] + lo[1]) / 2.0), 6.0)
        if z is None:
            return None, "横截线 x=%.2f 附近未找到标高文字" % cx
        X.append((up, lo, z))

    contours = []
    for i in range(len(X) - 1):
        (u1, l1, z1), (u2, l2, z2) = X[i], X[i + 1]
        _, su1 = proj(UP, cu, u1)
        _, su2 = proj(UP, cu, u2)
        _, sl1 = proj(DN, cd, l1)
        _, sl2 = proj(DN, cd, l2)
        for k in range(nseg):
            t = k / float(nseg)
            u = sample(UP, cu, su1 + (su2 - su1) * t)
            l = sample(DN, cd, sl1 + (sl2 - sl1) * t)
            z = z1 + (z2 - z1) * t
            # bd/P 已换算为米，此处不再乘 UNIT_SCALE
            contours.append([[u[0], u[1], z], [l[0], l[1], z]])
    note = ("最下面 6 段弧 S 形道路：图上 6 条横截线标高 %s，"
            "相邻横截线之间沿边线弧长 %d 等分，共 %d 条横截线（整条同标高），"
            "交 SU 原生「根据等高线创建」放样 TIN" %
            ("/".join("%g" % x[2] for x in X), nseg, len(contours)))
    return contours, note


def _contours_to_triangles(contours):
    """用户 2026-12-21 21:39：不用 SU 命令，直接用等高线建 TIN。

    每条等高线是 2 点横截线（连接两侧边线、整条同标高）。相邻两条等高线
    的 4 个端点构成四边形，剖成 2 个三角形铺满条带。

    关键：等高线端点顺序可能相邻翻转（dry-run 检测到 62 处），须先归一化——
    以首条为基准，后续每条比较「直接配对 vs 交换配对」的侧边距离和，取小者，
    保证同侧端点相连（否则三角形成蝴蝶结自交）。

    返回三角形列表 [[[x,y,z],[x,y,z],[x,y,z]], ...]（米坐标）。
    """
    cs = [list(c) for c in contours if len(c) >= 2]
    if len(cs) < 2:
        return []
    # 端点顺序归一化
    norm = [cs[0]]
    for i in range(1, len(cs)):
        prev, cur = norm[-1], list(cs[i])
        direct = math.dist(prev[0][:2], cur[0][:2]) + math.dist(prev[-1][:2], cur[-1][:2])
        swap = math.dist(prev[0][:2], cur[-1][:2]) + math.dist(prev[-1][:2], cur[0][:2])
        if swap < direct:
            cur = cur[::-1]
        norm.append(cur)
    tris = []
    for i in range(len(norm) - 1):
        A1, B1 = norm[i][0], norm[i][-1]
        A2, B2 = norm[i + 1][0], norm[i + 1][-1]
        for tri in ([A1, B1, B2], [A1, B2, A2]):
            # 过滤退化三角形（面积≈0，SU add_face 会报错）
            ux, uy = tri[1][0] - tri[0][0], tri[1][1] - tri[0][1]
            vx, vy = tri[2][0] - tri[0][0], tri[2][1] - tri[0][1]
            if abs(ux * vy - uy * vx) < 1e-9:
                continue
            tris.append([list(tri[0]), list(tri[1]), list(tri[2])])
    return tris


def _rule_contours_for_polygon(r, contours, elev_texts, nseg=10):
    """用户统一原则：横截线原始端点 a、b 即锚点（图纸直接给出左右侧，不推断）；
    相邻锚点间沿边界弧长，圆弧段 nseg 等分、直线段不细分；同标高点连成等高线。"""
    bd = list(r["poly"])
    if len(bd) < 3:
        return None, "边界点不足"
    bd.append(bd[0])
    bline = LineString(bd)
    L = bline.length
    if L <= 1e-6:
        return None, "边界长度无效"
    nedge = len(bd) - 1
    cum = [0.0]
    for a, b in zip(bd, bd[1:]):
        cum.append(cum[-1] + math.dist(a, b))
    arc_mask = list(r.get("arc_edge") or [False] * nedge)

    def _point_at(s):
        s = s % L
        for i in range(nedge):
            if cum[i] <= s <= cum[i + 1]:
                d = cum[i + 1] - cum[i]
                f = (s - cum[i]) / d if d > 1e-12 else 0.0
                return (bd[i][0] + f * (bd[i + 1][0] - bd[i][0]),
                        bd[i][1] + f * (bd[i + 1][1] - bd[i][1]))
        return bd[-1]

    # 1) 横截线原始端点直接作锚点，不做交点推断
    TOL = 400.0  # mm，端点贴边容差
    anchors = []
    seen = set()
    for c in contours:
        a0, b0 = c[3], c[4]
        z = float(c[1])
        if bline.distance(Point(a0)) > TOL or bline.distance(Point(b0)) > TOL:
            continue
        sa = bline.project(Point(a0))
        sb = bline.project(Point(b0))
        # 统一端点方向：弧长参数小的记为 a 侧
        if sa <= sb:
            a, b, s_a, s_b = a0, b0, sa, sb
        else:
            a, b, s_a, s_b = b0, a0, sb, sa
        key = (round(z, 3), round(s_a, 1), round(s_b, 1))
        if key in seen:
            continue
        seen.add(key)
        anchors.append({"z": z, "a": a, "b": b, "sa": s_a, "sb": s_b,
                        "mid": ((a[0] + b[0]) / 2.0, (a[1] + b[1]) / 2.0)})

    # 2) 端帽补锚点：短直边附近有标高文字且无横截线覆盖
    raw = r.get("raw") or []
    for i in range(len(raw)):
        j = (i + 1) % len(raw)
        if abs(float(raw[i][2])) > 1e-9:
            continue
        a = (float(raw[i][0]), float(raw[i][1]))
        b = (float(raw[j][0]), float(raw[j][1]))
        if not (500.0 <= math.dist(a, b) <= 15000.0):
            continue
        mid = ((a[0] + b[0]) / 2.0, (a[1] + b[1]) / 2.0)
        best = None
        for et in elev_texts:
            d = math.dist(mid, (et["x"], et["y"]))
            if d <= 2500.0 and (best is None or d < best[0]):
                best = (d, float(et["v"]))
        if best is not None:
            sa, sb = bline.project(Point(a)), bline.project(Point(b))
            if sa <= sb:
                aa, bb, s_a, s_b = a, b, sa, sb
            else:
                aa, bb, s_a, s_b = b, a, sb, sa
            key = (round(best[1], 3), round(s_a, 1), round(s_b, 1))
            if key in seen:
                continue
            seen.add(key)
            anchors.append({"z": best[1], "a": aa, "b": bb, "sa": s_a, "sb": s_b,
                            "mid": mid})

    if len(anchors) < 2:
        return None, "仅识别到 %d 个标高锚点，无法分段" % len(anchors)

    # 3) 按主方向排序锚点
    X = np.array([an["mid"] for an in anchors], float)
    try:
        _, _, vh = np.linalg.svd(X - X.mean(axis=0))
        axis = vh[0]
    except Exception:
        axis = np.array([1.0, 0.0])
    if axis[0] < 0:
        axis = -axis
    anchors.sort(key=lambda an: an["mid"][0] * axis[0] + an["mid"][1] * axis[1])

    # 4) 每段采样：圆弧段 nseg 等分，直线段不细分
    def _samples(s0, s1, z0, z1):
        D = (s1 - s0) % L
        if D < 1e-6:
            return [(0.0, _point_at(s0), z0), (0.0, _point_at(s1), z1)]
        target = s0 + D
        u = s0
        i = 0
        while i < nedge and cum[i + 1] < u - 1e-9:
            i += 1
        i = i % nedge
        portions = []
        guard = 0
        while u < target - 1e-7 and guard < nedge * 2 + 5:
            guard += 1
            edge_end = cum[i + 1]
            if edge_end <= u + 1e-9:
                i = (i + 1) % nedge
                continue
            stop = min(edge_end, target)
            if arc_mask[i]:
                run_start = u
                j = i
                run_end = stop
                while j + 1 < nedge and arc_mask[j + 1] and cum[j + 2] <= target + 1e-7:
                    j += 1
                    run_end = cum[j + 1]
                portions.append(("arc", run_start, run_end))
                u = run_end
                if u >= cum[j + 1] - 1e-7:
                    i = (j + 1) % nedge
                else:
                    i = j
            else:
                portions.append(("line", u, stop))
                u = stop
                if u >= edge_end - 1e-7:
                    i = (i + 1) % nedge
        out = [(0.0, _point_at(s0), z0)]
        for typ, a, b in portions:
            if typ == "arc":
                for k in range(1, nseg + 1):
                    ss = a + (b - a) * k / float(nseg)
                    zz = z0 + (z1 - z0) * ((ss - s0) / D)
                    out.append((ss - s0, _point_at(ss), zz))
            else:
                zz = z0 + (z1 - z0) * ((b - s0) / D)
                out.append((b - s0, _point_at(b), zz))
        if abs(out[-1][0] - D) > 1e-7:
            out.append((D, _point_at(s1), z1))
        else:
            out[-1] = (D, _point_at(s1), z1)
        return out

    def _point_at_z(samples, z):
        if not samples:
            return None
        for k in range(len(samples) - 1):
            za, zb = samples[k][2], samples[k + 1][2]
            if abs(za - zb) < 1e-12:
                continue
            if (za <= z <= zb) or (zb <= z <= za):
                t = (z - za) / (zb - za)
                pa, pb = samples[k][1], samples[k + 1][1]
                return (pa[0] + t * (pb[0] - pa[0]),
                        pa[1] + t * (pb[1] - pa[1]))
        return None

    contours_out = []
    for A, B in zip(anchors, anchors[1:]):
        s1 = _samples(A["sa"], B["sa"], A["z"], B["z"])
        s2 = _samples(A["sb"], B["sb"], A["z"], B["z"])
        if abs(A["z"] - B["z"]) < 1e-9:
            contours_out.append([[A["a"][0] * UNIT_SCALE, A["a"][1] * UNIT_SCALE, A["z"]],
                                 [A["b"][0] * UNIT_SCALE, A["b"][1] * UNIT_SCALE, A["z"]]])
            continue
        levels = [A["z"] + (B["z"] - A["z"]) * k / float(nseg) for k in range(nseg + 1)]
        for z in levels:
            p1 = _point_at_z(s1, z)
            p2 = _point_at_z(s2, z)
            if p1 is None or p2 is None:
                continue
            if math.dist(p1, p2) < 1e-6:
                continue
            contours_out.append([[p1[0] * UNIT_SCALE, p1[1] * UNIT_SCALE, z],
                                 [p2[0] * UNIT_SCALE, p2[1] * UNIT_SCALE, z]])

    seen_c = set()
    unique = []
    for c in contours_out:
        p1 = (round(c[0][0], 3), round(c[0][1], 3))
        p2 = (round(c[1][0], 3), round(c[1][1], 3))
        key = (round(c[0][2], 4),) + tuple(sorted((p1, p2)))
        if key in seen_c:
            continue
        seen_c.add(key)
        unique.append(c)
    if len(unique) < 2:
        return None, "统一规则仅生成 %d 条等高线" % len(unique)
    note = ("原始端点直连：%d 个锚点 z=%s；相邻锚点间圆弧段%d等分、直线段不分段，"
            "同标高点连成 %d 条等高线" %
            (len(anchors), "/".join("%g" % an["z"] for an in anchors), nseg, len(unique)))
    return unique, note


def _vertex_z(ring, cuts):
    """顶点标高：落在等高线上取该标高（锚点=硬约束），否则按到最近两条等高线距离插值。

    返回 (zs, anchor_mask)。anchor_mask[i]=True 表示顶点落在等高线上，
    其标高必须严格等于等高线值，后续共面投影不得修改——否则相邻子面共享
    边界标高会不一致（高度传递失败）。
    """
    zs = []
    amask = []
    for (x, y) in ring:
        ds = sorted((line.distance(Point(x, y)), z) for line, z, *_ in cuts)
        if ds and ds[0][0] < TOL_VERTEX_ON_LINE:
            zs.append(ds[0][1])
            amask.append(True)
        elif len(ds) >= 2:
            (d1, z1), (d2, z2) = ds[0], ds[1]
            zs.append((z1 * d2 + z2 * d1) / (d1 + d2) if d1 + d2 > 0 else z1)
            amask.append(False)
        elif ds:
            zs.append(ds[0][1])
            amask.append(False)
        else:
            zs.append(None)
            amask.append(False)
    return zs, amask


def _folded_vertex_z(ring, cuts, tol=300.0):
    """折叠块顶点标高：圈点（标高线与边线交点）标高固定，边线其余点沿边内插。

    规则（用户明确）：先定圈点标高——顶点落在标高线上（距离<tol）取该线标高
    （0/3/4/5/8，严格、硬约束）；其余顶点（含圆弧细分点、转折点）沿边线在
    相邻两个圈点之间按弧长线性内插。落在同一条标高线上的顶点必然同标高，
    公共边两侧严格一致（共线），不要求块内共面（块内不共面用曲面承载）。
    """
    import math as _m
    n = len(ring)
    is_anchor = [False] * n
    az = [None] * n
    for i, (x, y) in enumerate(ring):
        ds = sorted((line.distance(Point(x, y)), z) for line, z, *_ in cuts)
        if ds and ds[0][0] < tol:
            is_anchor[i] = True
            az[i] = ds[0][1]
    # 相邻顶点间弧长
    seg = [_m.dist(ring[i], ring[(i + 1) % n]) for i in range(n)]
    zs = [az[i] for i in range(n)]
    for i in range(n):
        if is_anchor[i]:
            continue
        # 向前找最近圈点：先移动一步再累加距离，避免紧邻锚点时距离误算为 0
        prev = None
        j = i; acc = 0.0
        for _ in range(n):
            j = (j - 1) % n
            acc += seg[j]
            if is_anchor[j]:
                prev = (j, acc); break
        # 向后找最近圈点：先累加当前段再移动
        nxt = None
        k = i; acc = 0.0
        for _ in range(n):
            acc += seg[k]
            k = (k + 1) % n
            if is_anchor[k]:
                nxt = (k, acc); break
        if prev and nxt:
            (pi, dl), (ni, dr) = prev, nxt
            zs[i] = (az[ni] * dl + az[pi] * dr) / (dl + dr) if dl + dr > 0 else az[pi]
        elif prev:
            zs[i] = az[prev[0]]
        elif nxt:
            zs[i] = az[nxt[0]]
        else:
            zs[i] = 0.0
    return zs


def _serpentine_part_z(ring, cuts, tol=300.0):
    """坡度推算面:每个子面按其命中的横截线定标高,不再沿闭合环绕圈找锚点。

    规则(用户 2026-12-21 20:40 确认:分段线是两条边线之间按长度比值直连,
    没有用中线):
      - 子面边界命中 >=2 条横截线 -> 取这两条线的 z,顶点按到两线的距离比值内插;
      - 只命中 1 条(末端/首端) -> 整块平推该横截线标高(不再绕环找到对侧锚点);
      - 命中 0 条 -> 平推最近横截线标高。
    cuts 元素为 (LineString, z, src, a, b),按里程顺序排列。
    """
    from shapely.geometry import Point
    n = len(cuts)
    if n == 0:
        return [FLAT_ELEV] * len(ring)
    hit = set()
    for (x, y) in ring:
        p = Point(x, y)
        for i, c in enumerate(cuts):
            if c[0].distance(p) < tol:
                hit.add(i)
                break
    if len(hit) >= 2:
        lo, hi = min(hit), max(hit)
        zlo, zhi = float(cuts[lo][1]), float(cuts[hi][1])
        out = []
        for (x, y) in ring:
            p = Point(x, y)
            d0 = cuts[lo][0].distance(p)
            d1 = cuts[hi][0].distance(p)
            t = d0 / (d0 + d1) if d0 + d1 > 0 else 0.5
            out.append(zlo + t * (zhi - zlo))
        return out
    k = min(hit) if hit else 0
    return [float(cuts[k][1])] * len(ring)


def split_folded(r, elev_texts, doc, contours):
    """把 10 顶点 L 形按内部标高拆线切成 3 块（截图 1/2/3，用户认可版本）。

    只处理：10 顶点、y0>39000、且内部恰有 2 条真正穿过图形的标高图层开口拆线。
    每块顶点标高由落在其上的标高线（锚点硬约束）决定，块内其余顶点按到两条
    标高线的距离插值；公共边落在同一条标高线上 → 两侧标高严格一致（无裂缝）。
    返回 [(sub, cuts, part), ...]；非折叠图形返回 None。
    """
    if not (r.get("nverts_raw", r["nverts"]) == 10 and r["y0"] > 39000):
        return None
    # 标高图层内部拆线（2 点开口线），限 x 范围
    cuts = []
    for e in doc.modelspace().query("LWPOLYLINE"):
        if e.closed or e.dxf.layer != CONTour_LAYER_NAME:
            continue
        pts = [(float(q[0]), float(q[1])) for q in e.get_points("xy")]
        if len(pts) == 2 and 59000 < pts[0][0] < 131000 and pts[0][1] > 44000:
            cuts.append(pts)
    mine = [c for c in cuts if r["x0"] - 2000 <= c[0][0] <= r["x1"] + 2000]
    # 多余选中的边界线不穿过图形内部，切分时会被 split() 忽略，不影响结果。
    pg = Polygon(r["poly"]).buffer(0)
    if not mine:
        return None

    def extend(a, b, d):
        dx, dy = b[0] - a[0], b[1] - a[1]
        L = math.hypot(dx, dy)
        if L == 0:
            return a, b
        ux, uy = dx / L, dy / L
        return ((a[0] - ux * d, a[1] - uy * d), (b[0] + ux * d, b[1] + uy * d))

    cur = [pg]
    for c in mine:
        line = LineString(extend(c[0], c[1], 3000))
        nxt = []
        for q in cur:
            if not line.intersects(q):
                nxt.append(q)
                continue
            nxt.extend([g for g in shapely_split(q, line).geoms if g.area > 1])
        cur = nxt
    if len(cur) != 3:
        return None

    # 标高文字按 (y降序, x升序) 排成 zpath
    ev = []
    for t in elev_texts:
        if r["x0"] - 2000 <= t["x"] <= r["x1"] + 2000 and \
           r["y0"] - 2000 <= t["y"] <= r["y1"] + 2000:
            ev.append((t["x"], t["y"], t["v"]))
    ev.sort(key=lambda q: (-q[1], q[0]))
    zpath = [q[2] for q in ev]
    if len(zpath) < 4:
        return None
    cur.sort(key=lambda g: (g.bounds[0], -g.bounds[1]))
    # 本 L 形内的标高线（锚点）：落在这些线上的顶点取该线标高，保证公共边一致
    mycuts = []
    for c in contours:
        a, b = c[3], c[4]
        mx, my = (a[0] + b[0]) / 2, (a[1] + b[1]) / 2
        if r["x0"] - 1500 <= mx <= r["x1"] + 1500 and \
           r["y0"] - 1500 <= my <= r["y1"] + 1500:
            mycuts.append(c)
    out = []
    for part, g in enumerate(cur, 1):
        ring = list(g.exterior.coords)[:-1]
        dedup = []
        for p in ring:
            if not dedup or math.dist(p, dedup[-1]) > 1.0:
                dedup.append(p)
        if len(dedup) > 1 and math.dist(dedup[0], dedup[-1]) <= 1.0:
            dedup.pop()
        xs = [p[0] for p in dedup]; ys = [p[1] for p in dedup]
        amask = _propagate_arc_mask(dedup, r["poly"], r.get("arc_edge"))
        sub = {"poly": dedup, "nverts": len(dedup), "arc_edge": amask,
               "x0": min(xs), "x1": max(xs), "y0": min(ys), "y1": max(ys)}
        out.append((sub, mycuts, part))
    return out


def _check_grade(r, grades, arrows, cuts):
    """坡度校验（不参与建模）：用等高线确定的两端标高，核对是否与坡度文字一致。

    坡度文字（上 X%）只描述两侧标高如何过渡，不是定标高的依据。
    两端标高来自等高线（含共线传播）。校验：|Δz| / 水平跨度 ≈ 坡度。
    返回 {"status": "一致"/"冲突"/"缺标高", "detail": ...} 或 None（无坡度文字）。
    """
    g = None
    for gr in grades:
        if r["x0"] - 1500 <= gr["x"] <= r["x1"] + 1500 and \
           r["y0"] - 1500 <= gr["y"] <= r["y1"] + 1500:
            g = gr
            break
    if g is None:
        return None
    if len(cuts) < 2:
        return {"status": "缺标高",
                "detail": "坡度 %s 但等高线不足2条，无法用两端标高校验" % g["text"]}
    # 取本图形内标高最小/最大的两条等高线作为两端
    zs = sorted(set(round(c[1], 3) for c in cuts))
    zlo, zhi = zs[0], zs[-1]
    dz = zhi - zlo
    # 水平跨度：沿主导方向（x 或 y）的图形尺寸
    span_x = (r["x1"] - r["x0"]) * UNIT_SCALE
    span_y = (r["y1"] - r["y0"]) * UNIT_SCALE
    # 判断坡度方向：箭头近似水平则沿 x，近似垂直则沿 y
    span = span_x
    ar = None
    for a in arrows:
        if r["x0"] - 1500 <= a["apex"][0] <= r["x1"] + 1500 and \
           r["y0"] - 1500 <= a["apex"][1] <= r["y1"] + 1500:
            ar = a
            break
    if ar:
        ax, ay = ar["dir"]
        if abs(ay) > abs(ax):   # 竖向坡
            span = span_y
    if span <= 0:
        return None
    cal = dz / span
    gv = g["g"]
    ok = abs(cal - gv) <= max(0.02, gv * 0.15)
    status = "一致" if ok else "冲突"
    detail = ("坡度 %s：两端标高 %.3f→%.3f（Δz=%.3f），跨度 %.2fm，"
              "算得 %.1f%% %s 标注 %.0f%%" %
              (g["text"], zlo, zhi, dz, span, cal * 100,
               "≈" if ok else "≠", gv * 100))
    return {"status": status, "detail": detail}


def _grades_inside(r, grades, poly_geom):
    """落在图形内部、且沿主轴排序的坡度标注 [(s_mm, g, text)]。"""
    from shapely.geometry import Point
    x0, y0, x1, y1 = r["x0"], r["y0"], r["x1"], r["y1"]
    # 主轴：低端(x最小) -> 高端(x最大) 的中心连线
    def center_near(xv, tol=600):
        sel = [p for p in r["poly"] if abs(p[0] - xv) < tol]
        if not sel:
            return (xv, (y0 + y1) / 2)
        return (sum(p[0] for p in sel) / len(sel), sum(p[1] for p in sel) / len(sel))
    c0 = center_near(x0); c1 = center_near(x1)
    dx, dy = c1[0] - c0[0], c1[1] - c0[1]
    L = math.hypot(dx, dy)
    if L == 0:
        return [], None
    ux, uy = dx / L, dy / L
    def proj(x, y):
        return (x - c0[0]) * ux + (y - c0[1]) * uy
    out = []
    for gr in grades:
        if not (x0 - 1500 <= gr["x"] <= x1 + 1500 and y0 - 1500 <= gr["y"] <= y1 + 1500):
            continue
        if poly_geom is not None and not poly_geom.buffer(50).contains(Point(gr["x"], gr["y"])):
            continue
        out.append((proj(gr["x"], gr["y"]), gr["g"], gr["text"]))
    out.sort(key=lambda t: t[0])
    return out, (c0, c1, ux, uy, L)


def _serpentine_cuts(r, pg, doc, grades, arrows):
    """无标高数字的 S 形带状道路：低端=0，横截线分段，按段内坡度×段长累计标高。

    只取真正穿过图形的标高图层横截线作为分段点；段内坡度标注（落在图形内）
    决定该段坡度；末端无横截线/标注处按最末标高平推（保守不外推）。
    返回 (cuts, notes) —— cuts 为与等高线同结构的 (LineString, z, src, a, b)。
    """
    # 1) 穿过本图形的标高图层横截线：直接从标高图层原始线段取，限长 1500~5000，且真正穿过图形。
    cross = []
    seen = set()
    raw = []
    for e in doc.modelspace().query("LINE"):
        if e.dxf.layer != CONTour_LAYER_NAME:
            continue
        raw.append(((float(e.dxf.start.x), float(e.dxf.start.y)),
                    (float(e.dxf.end.x), float(e.dxf.end.y))))
    for e in doc.modelspace().query("LWPOLYLINE"):
        if e.dxf.layer != CONTour_LAYER_NAME or e.closed:
            continue
        p = [(float(q[0]), float(q[1])) for q in e.get_points("xy")]
        if len(p) == 2:
            raw.append((p[0], p[1]))
    for a, b in raw:
        Lseg = math.dist(a, b)
        if not (1500 <= Lseg <= 5000):
            continue
        key = (tuple(round(v) for v in a), tuple(round(v) for v in b))
        if key in seen:
            continue
        ls0 = LineString([a, b])
        if not pg.intersects(ls0):
            continue
        inter = pg.intersection(ls0)
        if inter.is_empty:
            continue
        seen.add(key)
        dx, dy = b[0] - a[0], b[1] - a[1]
        A = (a[0] - dx * 20, a[1] - dy * 20)
        B = (b[0] + dx * 20, b[1] + dy * 20)
        cross.append((a, b, LineString([A, B]), inter.length))
    if len(cross) < 2:
        return [], []
    # 2) 主轴与坡度标注
    ginfo, axis = _grades_inside(r, grades, pg)
    if axis is None:
        return [], []
    c0, c1, ux, uy, L = axis
    def proj(x, y):
        return (x - c0[0]) * ux + (y - c0[1]) * uy
    # 横截线按里程排序
    segs = []
    for a, b, ls, ilen in cross:
        mx, my = (a[0] + b[0]) / 2, (a[1] + b[1]) / 2
        segs.append((proj(mx, my), a, b, ls))
    segs.sort(key=lambda t: t[0])
    # 3) 低端 z=0，逐段累计
    z = 0.0
    cuts = []
    notes = []
    last_grade = 0.0
    for i, (s, a, b, ls) in enumerate(segs):
        if i > 0:
            s_prev = segs[i - 1][0]
            seg_len = (s - s_prev) * 0.001  # mm -> m
            # 该段坡度：取里程落在 (s_prev, s) 内的标注；无则沿用上一段
            in_seg = [g for sp, g, _ in ginfo if s_prev - 1 <= sp < s]
            if in_seg:
                grade = in_seg[-1]
                gsrc = "上%.0f%%" % (grade * 100)
                last_grade = grade
            elif i == 1 and ginfo:
                grade = ginfo[0][1]
                gsrc = "上%.0f%%(首段沿用)" % (grade * 100)
                last_grade = grade
            else:
                grade = last_grade
                gsrc = "沿用上段%.0f%%" % (last_grade * 100) if last_grade else "无坡度标注(平推)"
            z += grade * seg_len
        else:
            gsrc = "低端基准0"
        A = (a[0] - (b[0] - a[0]) * 20, a[1] - (b[1] - a[1]) * 20)
        B = (b[0] + (b[0] - a[0]) * 20, b[1] + (b[1] - a[1]) * 20)
        line = LineString([A, B])
        src = "坡度推算(低端0)"
        cuts.append((line, z, src, a, b))
        notes.append("s=%.1fm 横截线标高 %.3fm（%s）" % (s * 0.001, z, gsrc))
    return cuts, notes


def _centerline_profile(r, cuts, nmid=200):
    """用户 2026-12-21 20:21 曲线坡段规则：中线分段算标高 + 径向延伸定边线标高。

    S 形道路闭合线由两侧边界 + 两端封头组成。本函数：
      1) 找两端折返点，拆成两条同向边界链；
      2) 按弧长等距配对取中点 → 中线（nmid 段）；
      3) 横截线(cuts)投影到中线定位锚点里程，低端=0 沿中线弧长累计标高；
      4) 提供 profile_z(x,y)：任一点径向投影到中线，取对应里程的标高。

    返回 (profile_z, info) 或 (None, reason)。
    """
    import math as _m
    from shapely.geometry import LineString, Point
    pts = [(float(p[0]), float(p[1])) for p in r["poly"]]
    n = len(pts)
    if n < 20:
        return None, "点数不足，无法提中线"

    # 1) 找两端折返点：闭合线上转角最尖锐的两点（相隔较远）
    def turn(i):
        p0, p1, p2 = pts[(i - 1) % n], pts[i], pts[(i + 1) % n]
        ax, ay = p1[0] - p0[0], p1[1] - p0[1]
        bx, by = p2[0] - p1[0], p2[1] - p1[1]
        la, lb = _m.hypot(ax, ay), _m.hypot(bx, by)
        if la < 1e-9 or lb < 1e-9:
            return 0.0
        dot = (ax * bx + ay * by) / (la * lb)
        return _m.acos(max(-1.0, min(1.0, dot)))
    # 两端封头各有 2 个直角顶点（如本图 0/2117 与 2075/2076），
    # 取所有大转角点按环位置聚成 2 组，每组取中点作为该端折返点。
    sharp = [i for i in range(n) if turn(i) > 1.0]  # >约57°
    if len(sharp) < 2:
        return None, "未找到两端折返点"
    def arc_dist(a, b):
        return min((a - b) % n, (b - a) % n)
    groups = []
    for i in sorted(sharp, key=lambda i: turn(i), reverse=True):
        placed = False
        for g in groups:
            if arc_dist(i, g[0]) < n // 8:
                g.append(i); placed = True; break
        if not placed:
            groups.append([i])
    # 取最大的两组（点数最多/转角最强）
    groups = [g for g in groups if len(g) >= 1]
    if len(groups) < 2:
        return None, "未找到两端折返点"
    groups.sort(key=lambda g: sum(turn(i) for i in g), reverse=True)
    groups = groups[:2]
    def group_center(g):
        # 环上取平均，处理绕回
        g = sorted(g)
        return g[len(g) // 2] if arc_dist(g[0], g[-1]) < n // 4 else g[0]
    i0, i1 = sorted(group_center(g) for g in groups)
    # 两条链：i0->i1 与 i1->i0
    A = [pts[(i0 + k) % n] for k in range((i1 - i0) % n + 1)]
    B = [pts[(i1 + k) % n] for k in range((i0 - i1) % n + 1)]

    def cumlen(P):
        c = [0.0]
        for p, q in zip(P, P[1:]):
            c.append(c[-1] + _m.dist(p, q))
        return c

    ca, cb = cumlen(A), cumlen(B)
    LA, LB = ca[-1], cb[-1]
    if LA < 1e-9 or LB < 1e-9:
        return None, "边界链长度为0"

    def sample(P, cum, t):
        for i in range(len(cum) - 1):
            if cum[i] <= t <= cum[i + 1]:
                seg = cum[i + 1] - cum[i]
                f = (t - cum[i]) / seg if seg > 0 else 0.0
                return (P[i][0] + f * (P[i + 1][0] - P[i][0]),
                        P[i][1] + f * (P[i + 1][1] - P[i][1]))
        return P[-1]

    # 2) 中线：等弧长配对取中点（A 低端->高端，B 需同向：i0 端对齐）
    # A 从 i0 起；B 从 i1 起，需反转使 i0 端对齐
    Bf = B[::-1]
    cb_f = cumlen(Bf)
    mid = []
    for k in range(nmid + 1):
        a = sample(A, ca, LA * k / nmid)
        b = sample(Bf, cb_f, cb_f[-1] * k / nmid)
        mid.append(((a[0] + b[0]) / 2.0, (a[1] + b[1]) / 2.0))
    mid_cum = cumlen(mid)
    Lmid = mid_cum[-1]

    # 3) 横截线投影到中线 → 锚点（里程 mm, 标高 m）
    anchors = []
    for c in cuts:
        ln = c[0]
        z = float(c[1])
        # 用中线采样点找最近里程
        best = None
        for k in range(nmid + 1):
            d = ln.distance(Point(mid[k]))
            if best is None or d < best[0]:
                best = (d, mid_cum[k])
        if best and best[0] < 8000:  # 8m 内认为该横截线穿过中线
            anchors.append((best[1], z))
    anchors.sort()
    # 去重（里程相近取均值）
    merged = []
    for s, z in anchors:
        if merged and abs(s - merged[-1][0]) < 3000:
            merged[-1] = ((merged[-1][0] + s) / 2.0, (merged[-1][1] + z) / 2.0)
        else:
            merged.append((s, z))
    anchors = merged
    if len(anchors) < 2:
        return None, "中线锚点不足2个"
    # 里程 -> 标高：锚点间线性内插；锚点外平推
    def z_at_s(s):
        if s <= anchors[0][0]:
            return anchors[0][1]
        if s >= anchors[-1][0]:
            return anchors[-1][1]
        for (s0, z0), (s1, z1) in zip(anchors, anchors[1:]):
            if s0 <= s <= s1:
                f = (s - s0) / (s1 - s0) if s1 > s0 else 0.0
                return z0 + f * (z1 - z0)
        return anchors[-1][1]

    # 4) profile_z：任一点径向投影到中线取里程标高
    # 预计算中线各点切向法向
    normals = []
    for k in range(nmid + 1):
        p0 = mid[max(0, k - 2)]
        p1 = mid[min(nmid, k + 2)]
        tx, ty = p1[0] - p0[0], p1[1] - p0[1]
        L = _m.hypot(tx, ty)
        normals.append((-ty / L, tx / L) if L > 1e-9 else (0.0, 1.0))

    def profile_z(x, y):
        # 找最近中线点（径向投影近似：最近点方向≈法向）
        best = None
        for k in range(nmid + 1):
            d2 = (mid[k][0] - x) ** 2 + (mid[k][1] - y) ** 2
            if best is None or d2 < best[0]:
                best = (d2, k)
        if best is None:
            return z_at_s(0.0)
        return z_at_s(mid_cum[best[1]])

    info = "中线%d点 长%.1fm 锚点%d个 %s" % (
        nmid + 1, Lmid / 1000.0, len(anchors),
        "/".join("%.1fm@%.2f" % (a[0] / 1000.0, a[1]) for a in anchors))
    return profile_z, info


def build_model(slopes, contours, elev_texts, grades, arrows, doc=None):
    surfaces = []
    processing = []
    for idx, r in enumerate(slopes, 1):
        name = "坡面%02d" % idx
        # 用户统一原则：所有含坡闭合图形按同一边线规则分段。
        # 横截线锚点固定；相邻锚点间圆弧段10等分、直线段不分段；同标高点连成等高线。
        rule_lines, rule_note = _rule_contours_for_polygon(r, contours, elev_texts, nseg=10)
        if rule_lines:
            tris = _contours_to_triangles(rule_lines)
            boundary_m = [[x * UNIT_SCALE, y * UNIT_SCALE, 0.0] for x, y in r["poly"]]
            barea = abs(Polygon([(p[0], p[1]) for p in boundary_m]).area)
            tarea = sum(abs((b[0] - a[0]) * (c[1] - a[1]) -
                            (b[1] - a[1]) * (c[0] - a[0])) / 2.0
                        for a, b, c in tris)
            cover = (tarea / barea) if barea > 1e-9 else 0.0
            s = {
                "name": name, "shape": "TIN曲面",
                "ncontours": len(rule_lines), "source_layer": r["layer"],
                "bbox": [r["x0"] * UNIT_SCALE, r["y0"] * UNIT_SCALE,
                         r["x1"] * UNIT_SCALE, r["y1"] * UNIT_SCALE],
                "z0": round(min(p[2] for c in rule_lines for p in c), 3),
                "z1": round(max(p[2] for c in rule_lines for p in c), 3),
                "kind": "fc-tin", "assumed": False, "serpentine": False,
                "warnings": ["统一边线规则分段（几何加工）"],
                "source": ["坡道图层闭合线", "标高图层横截线", "边线弧长10等分+同标高连线"],
                "contours": rule_lines, "boundary": boundary_m,
                "split_from": False, "coplanar_dev_mm": 0.0,
            }
            if tris and 0.9 <= cover <= 1.1:
                s["triangles"] = tris
            surfaces.append(s)
            processing.append({"face": name, "type": "统一边线规则分段",
                               "detail": rule_note + ("；直建TIN覆盖度%.3f" % cover if tris else "；回退SU放样")})
            continue
        # 折叠 L 形：按内部标高拆线切成 3 块，顶点标高由标高线锚点硬约束决定，
        # 公共边两侧严格同标高（消除红圈楔形裂缝）。块内不共面则三角化。
        fold = split_folded(r, elev_texts, doc, contours) if doc is not None else None
        if fold:
            processing.append({"face": name, "type": "折叠图形按拆线切3块+圈点固定+圆弧",
                               "detail": "10顶点L形按内部2条标高拆线切成3块；恢复DXF圆弧(bulge)；"
                                          "圈点标高固定取标高线值，边线其余点沿边内插；"
                                          "公共边两侧严格共线（不要求块内共面）；块内不共面用网格曲面（几何加工）"})
            for sub, mycuts, part in fold:
                ring = sub["poly"]
                zs = _folded_vertex_z(ring, mycuts)
                # 无标高线的顶点按块内最近标高填充（明示）
                if any(z is None for z in zs):
                    known = [z for z in zs if z is not None]
                    fill = known[0] if known else FLAT_ELEV
                    zs = [fill if z is None else z for z in zs]
                    processing.append({"face": "折叠面%02d-%d" % (idx, part),
                                       "type": "无标高顶点填充",
                                       "detail": "部分顶点无相邻标高线，按块内已知标高 %.3f 填充" % fill})
                pts3 = [[px * UNIT_SCALE, py * UNIT_SCALE, z] for (px, py), z in zip(ring, zs)]
                dev = _coplanar_dev(pts3)
                base = {
                    "source_layer": r["layer"], "assumed": False, "serpentine": False,
                    "source": ["坡道图层闭合线", "标高图层拆线", "圈点固定+边线内插", "DXF圆弧恢复"],
                    "split_from": True, "split_part": part,
                    "kind": "fold-linear", "coplanar_dev_mm": round(dev, 3),
                    "warnings": ["折叠图形第%d块，圈点标高固定、边线内插；共线严格一致；圆弧已恢复" % part],
                }
                # 用户 2026-12-21 18:00 明确规则：左右边线相同标高连线成平滑曲面。
                # 无论共面与否一律用直纹面放样；共面块退化为单面。
                # 帽边 contour：本块 lo/hi 标高对应的标高线端点，用于公共边对齐（消除裂缝）。
                zlo_b = min(z for z in zs if z is not None)
                zhi_b = max(z for z in zs if z is not None)
                cap_contours = {}
                for zcap in (zlo_b, zhi_b):
                    for c in mycuts:
                        if abs(c[1] - zcap) > 0.01:
                            continue
                        ca, cb = c[3], c[4]
                        # 该 contour 端点须落在本块范围内（含容差）
                        if (sub["x0"] - 3000 <= ca[0] <= sub["x1"] + 3000 and
                                sub["x0"] - 3000 <= cb[0] <= sub["x1"] + 3000 and
                                sub["y0"] - 3000 <= ca[1] <= sub["y1"] + 3000 and
                                sub["y0"] - 3000 <= cb[1] <= sub["y1"] + 3000):
                            cap_contours[round(zcap, 3)] = (ca, cb)
                            break
                clines, clnote = _contour_lines(
                    ring, pts3, zs, cap_contours=cap_contours,
                    anchor_elevs=[c[1] for c in mycuts],
                    arc_edge=sub.get("arc_edge"))
                if clines is None:
                    # 等高面（zlo==zhi）→ 单面
                    s = dict(base)
                    s.update({
                        "name": "折叠面%02d-%d" % (idx, part), "shape": "多边形",
                        "nverts": len(ring),
                        "bbox": [sub["x0"] * UNIT_SCALE, sub["y0"] * UNIT_SCALE,
                                 sub["x1"] * UNIT_SCALE, sub["y1"] * UNIT_SCALE],
                        "z0": round(min(p[2] for p in pts3), 3),
                        "z1": round(max(p[2] for p in pts3), 3),
                        "points_m": pts3, "kind": "fold-linear",
                    })
                    surfaces.append(s)
                else:
                    processing.append({"face": "折叠面%02d-%d" % (idx, part),
                                       "type": "等高线+SU原生放样",
                                       "detail": clnote})
                    s = dict(base)
                    s.update({
                        "name": "折叠面%02d-%d" % (idx, part), "shape": "TIN曲面",
                        "ncontours": len(clines),
                        "bbox": [sub["x0"] * UNIT_SCALE, sub["y0"] * UNIT_SCALE,
                                 sub["x1"] * UNIT_SCALE, sub["y1"] * UNIT_SCALE],
                        "z0": round(min(p[2] for c in clines for p in c), 3),
                        "z1": round(max(p[2] for c in clines for p in c), 3),
                        "contours": clines, "kind": "fc-tin",
                        "boundary": pts3,
                        "warnings": base["warnings"] + ["等高线交 SU「根据等高线创建」放样为 TIN（几何加工）"],
                    })
                    surfaces.append(s)
            continue
        poly = r["poly"]
        pg = Polygon(poly).buffer(0)
        # 用户 2026-12-21 21:32：最下面这条 6 段弧 S 形道路（图上横截线 1/2/3/4/6/10）
        # 专用分支：每段沿边线弧长 10 等分，配对横截线交 SU 放样。不走普通标高切割。
        # nbulge==6 + y0<80m 唯一识别最下面这条 6 段弧 S 形道路
        if doc is not None and r.get("nbulge") == 6 and r["y0"] < 80000.0:
            arc_lines, arc_note = _arcseg10_contours(r, doc, nseg=10)
            if arc_lines:
                s = {
                    "name": name, "shape": "TIN曲面",
                    "ncontours": len(arc_lines),
                    "source_layer": r["layer"],
                    "bbox": [r["x0"] * UNIT_SCALE, r["y0"] * UNIT_SCALE,
                             r["x1"] * UNIT_SCALE, r["y1"] * UNIT_SCALE],
                    "z0": round(min(p[2] for c in arc_lines for p in c), 3),
                    "z1": round(max(p[2] for c in arc_lines for p in c), 3),
                    "kind": "fc-tin", "assumed": False, "serpentine": False,
                    "warnings": ["图上横截线每段10等分，等高线交 SU 放样 TIN（几何加工）"],
                    "source": ["坡道图层闭合线（6段圆弧）", "标高图层横截线", "图上文字标高"],
                    "contours": arc_lines,
                    "boundary": [[x * UNIT_SCALE, y * UNIT_SCALE, 1.0] for x, y in r["poly"]],
                    "split_from": False, "coplanar_dev_mm": 0.0,
                }
                surfaces.append(s)
                processing.append({"face": name, "type": "弧段横截线每段10等分",
                                   "detail": arc_note})
                continue
        # 本图形内的等高线（中点落在 bbox 附近）
        cuts = []
        for c in contours:
            a, b = c[3], c[4]
            mx, my = (a[0] + b[0]) / 2, (a[1] + b[1]) / 2
            if r["x0"] - 1500 <= mx <= r["x1"] + 1500 and \
               r["y0"] - 1500 <= my <= r["y1"] + 1500:
                cuts.append(c)

        # 判定：本图形内是否有标高数字落在多边形内。
        # 无标高数字 -> S形带状道路，用「低端0 + 坡度×段长」推算（R7）。
        from shapely.geometry import Point
        has_elev = any(pg.buffer(50).contains(Point(et["x"], et["y"])) for et in elev_texts)
        serpentine_notes = []
        center_profile = None
        if not has_elev and doc is not None:
            scuts, snotes = _serpentine_cuts(r, pg, doc, grades, arrows)
            if scuts:
                cuts = scuts
                serpentine_notes = snotes
                processing.append({"face": name, "type": "坡度推算标高",
                                   "detail": "图形内无标高数字，按低端0+坡度×段长推算；" +
                                             "；".join(snotes)})
                # 用户 2026-12-21 21:07 明确规则：上边线 A→B 弧段 10 均分、
                # 下边线 C→D 弧段 10 均分，配对成横截线（整条同标高），交 SU 放样。
                # 不再用水平面切边界、不再按坡度×段长推算。
                abclines, abnote = _serpentine_abcd_contours(r, doc, z0=5.0, z1=10.0, nseg=10)
                if abclines:
                    s = {
                        "name": name, "shape": "TIN曲面",
                        "ncontours": len(abclines),
                        "source_layer": r["layer"],
                        "bbox": [r["x0"] * UNIT_SCALE, r["y0"] * UNIT_SCALE,
                                 r["x1"] * UNIT_SCALE, r["y1"] * UNIT_SCALE],
                        "z0": 5.0, "z1": 10.0, "kind": "fc-tin",
                        "assumed": True, "serpentine": True,
                        "warnings": ["等高线交 SU「根据等高线创建」放样 TIN（几何加工）"],
                        "source": ["坡道图层闭合线", "A→B/C→D 弧段10均分横截线"],
                        "contours": abclines,
                        "boundary": [[x * UNIT_SCALE, y * UNIT_SCALE, 5.0] for x, y in r["poly"]],
                        "split_from": False, "coplanar_dev_mm": 0.0,
                    }
                    surfaces.append(s)
                    processing.append({"face": name, "type": "AB/CD弧段10均分横截线",
                                       "detail": abnote})
                    continue
                else:
                    processing.append({"face": name, "type": "AB/CD弧段10均分失败",
                                       "detail": abnote + "（回退原坡度推算）"})
        # 本面是否用到「共线传播」得到的等高线（标高非直接文字标注）
        collinear_used = any(isinstance(c[2], str) and c[2].startswith("共线传播") for c in cuts)
        # 坡度只作校验：核对两端标高差 / 水平跨度 是否约等于坡度文字。
        # 标高来自等高线（含共线传播），不再用坡度「推算」远端标高。
        if not serpentine_notes:  # 坡度推算面不再做坡度校验（其标高本身来自坡度）
            grade_check = _check_grade(r, grades, arrows, cuts)
            if grade_check and grade_check.get("status") in ("冲突", "缺标高"):
                processing.append({"face": name, "type": "坡度校验" + grade_check["status"],
                                   "detail": grade_check["detail"]})

        # 切割
        parts = [pg]
        for c in cuts:
            line = c[0]
            nxt = []
            for p in parts:
                try:
                    res = shapely_split(p, line)
                    nxt.extend([g for g in res.geoms if g.area > 1])
                except Exception:
                    nxt.append(p)
            parts = nxt
        if len(parts) > 1:
            processing.append({"face": name, "type": "等高线切割",
                               "detail": "1 个坡道闭合图形按 %d 条等高线切成 %d 个子面（几何加工）" %
                                         (len(cuts), len(parts))})

        # 子面定标高
        for k, p in enumerate(parts, 1):
            ring = list(p.exterior.coords)[:-1]
            dedup = []
            for q in ring:
                if not dedup or math.dist(q, dedup[-1]) > 1.0:
                    dedup.append(q)
            if len(dedup) > 1 and math.dist(dedup[0], dedup[-1]) <= 1.0:
                dedup.pop()
            ring = dedup
            # 用户 2026-12-21 20:12：坡度推算面（S形道路）改用沿边弧长在相邻
            # 横截线锚点间内插，替代 _vertex_z 的"到最近两条等高线距离加权"。
            # 后者在 S 形回弯处距离排序翻转，产生 1.17m 标高断崖（截图问题）。
            # 仅当该子面跨过 ≥2 个不同横截线标高时才用弧长内插；
            # 只有一个锚点（如末端段）时 _folded_vertex_z 会整块平推成等高面，
            # 此时回退 _vertex_z 保留距离加权渐变。
            use_arc_z = False
            if serpentine_notes:
                # 该子面边界上实际命中的不同横截线标高数
                hit_z = set()
                for (x, y) in ring:
                    for c in cuts:
                        if c[0].distance(Point(x, y)) < 300.0:
                            hit_z.add(round(c[1], 3))
                            break
                use_arc_z = len(hit_z) >= 2
            if serpentine_notes:
                # 用户 20:40：分段线是两条边线之间按长度比值直连，不求中线。
                # 每个子面按命中的横截线定标高；末端只命中一条时平推，不再绕环。
                zs = _serpentine_part_z(ring, cuts, tol=300.0)
                amask = [False] * len(zs)
            elif use_arc_z:
                zs = _folded_vertex_z(ring, cuts, tol=300.0)
                amask = [False] * len(zs)
            else:
                zs, amask = _vertex_z(ring, cuts)
            pname = name if len(parts) == 1 else "%s-%d" % (name, k)
            if any(z is None for z in zs):
                zs = [FLAT_ELEV if z is None else z for z in zs]
                processing.append({"face": pname, "type": "无标高顶点填0",
                                   "detail": "部分顶点无相邻等高线，按 z=0 处理"})
            pts3 = [[x * UNIT_SCALE, y * UNIT_SCALE, z] for (x, y), z in zip(ring, zs)]
            # 共面检测：落在等高线上的锚点标高是硬约束，不得修改，
            # 否则相邻子面共享的共线标高不一致（高度传递失败）。
            dev = _coplanar_dev(pts3)
            # 用户 2026-12-21 18:00「所有图形」规则：非共面块也用左右边线同标高
            # 连线的直纹曲面，替代 earcut 放射三角面。顶点密集曲面（>20）仍投影平面，
            # 避免圆弧细分点导致过多碎片。
            # 用户 2026-12-21 19:11：全部面走 SU 放样，取消顶点数/共面门槛
            if True:
                clines, clnote = _contour_lines(
                    ring, pts3, zs, anchor_elevs=[c[1] for c in cuts],
                    arc_edge=_propagate_arc_mask(ring, r["poly"], r.get("arc_edge")),
                    max_levels=48 if serpentine_notes else None)
                if clines is None:
                    processing.append({"face": pname, "type": "等高面单面",
                                       "detail": clnote + "（SU 放样至少需两条不同标高线，保持单面）"})
                if clines is not None:
                    processing.append({"face": pname, "type": "等高线+SU原生放样",
                                       "detail": clnote})
                    s = {
                        "name": pname, "shape": "TIN曲面",
                        "ncontours": len(clines),
                        "source_layer": r["layer"],
                        "bbox": [r["x0"] * UNIT_SCALE, r["y0"] * UNIT_SCALE,
                                 r["x1"] * UNIT_SCALE, r["y1"] * UNIT_SCALE],
                        "z0": round(min(p[2] for c in clines for p in c), 3),
                        "z1": round(max(p[2] for c in clines for p in c), 3),
                        "kind": "fc-tin",
                        "assumed": collinear_used or bool(serpentine_notes),
                        "serpentine": bool(serpentine_notes),
                        "warnings": ["等高线交 SU「根据等高线创建」放样为 TIN（几何加工）"],
                        "source": ["坡道图层闭合线", "标高图层等高线切割", "等高线内插+SU原生TIN"],
                        "contours": clines,
                        "boundary": pts3,
                        "split_from": len(parts) > 1,
                        "coplanar_dev_mm": round(dev, 3),
                    }
                    if collinear_used:
                        s["warnings"].append("部分等高线标高由共线传播继承（非紧邻文字标注）")
                        s["source"].append("共线传播定标高")
                    if serpentine_notes:
                        s["warnings"].append("低端标高假设为0，各段按坡度×段长推算（非实测）")
                        s["source"].append("坡度分段推算")
                    surfaces.append(s)
                    continue
            tri_faces = []
            if dev > 1.0 and len(ring) <= 20:
                # 折叠坡面（少量顶点、四角标高不同）：三角化，每个三角形天然共面，
                # 锚点标高严格保留，共线两侧标高一致。
                ids = _triangulate_ring(ring)
                if ids:
                    tri_faces = [[pts3[i] for i in tri] for tri in ids]
                    processing.append({"face": pname, "type": "非共面三角化",
                                       "detail": "子面顶点标高不同（偏离 %.2fmm），按等高线锚点标高三角化为 %d 个平面三角形；"
                                                 "共线两侧标高严格一致（几何加工）" % (dev, len(tri_faces))})
                else:
                    tri_faces = [pts3]
            elif dev > 1.0 and len(ring) > 20:
                # 顶点密集的平滑曲线道路（如 P01）：三角化会产生上千碎片，
                # 改为投影到最小二乘平面（平滑逼近），明示加工。
                zp = _project_to_plane(pts3)
                tri_faces = [[[p[0], p[1], z] for p, z in zip(pts3, zp)]]
                processing.append({"face": pname, "type": "曲面平面化",
                                   "detail": "顶点密集曲线面（%d 顶点，偏离 %.2fmm），投影到最小二乘平面平滑逼近（几何加工）"
                                             % (len(ring), dev)})
            else:
                tri_faces = [pts3]
            if not tri_faces:
                tri_faces = [pts3]

            ntri = len(tri_faces)
            for ti, face_pts in enumerate(tri_faces, 1):
                fname = pname if ntri == 1 else "%sT%d" % (pname, ti)
                s = {
                    "name": fname, "shape": "三角形" if ntri > 1 else ("多边形" if len(ring) != 4 else "矩形"),
                    "nverts": len(face_pts), "source_layer": r["layer"],
                    "bbox": [r["x0"] * UNIT_SCALE, r["y0"] * UNIT_SCALE,
                             r["x1"] * UNIT_SCALE, r["y1"] * UNIT_SCALE],
                    "z0": round(min(pt[2] for pt in face_pts), 3),
                    "z1": round(max(pt[2] for pt in face_pts), 3),
                    "kind": "contour-cut" if cuts else "flat",
                    "assumed": collinear_used or bool(serpentine_notes),
                    "serpentine": bool(serpentine_notes),
                    "warnings": [], "source": ["坡道图层闭合线", "标高图层等高线切割"],
                    "points_m": face_pts,
                    "split_from": len(parts) > 1 or ntri > 1,
                    "coplanar_dev_mm": round(dev, 3),
                }
                if ntri > 1:
                    s["warnings"].append("非共面坡面已三角化，共线锚点标高严格保留")
                    s["source"].append("非共面三角化")
                if collinear_used:
                    s["warnings"].append("部分等高线标高由共线传播继承（非紧邻文字标注）")
                    s["source"].append("共线传播定标高")
                if serpentine_notes:
                    s["warnings"].append("低端标高假设为0，各段按坡度×段长推算（非实测）")
                    s["source"].append("坡度分段推算")
                surfaces.append(s)
    # 用户 2026-12-21 21:39：不用 SU 命令，直接用等高线建 TIN。
    # 给每个有 contours 的面附加 triangles（等高线归一化 + 四边形剖分）。
    # 复杂面（同一标高多条交线，非横截线型）直建会溢出——用三角形面积和 vs
    # 边界面积的覆盖度判定：偏离 [0.9,1.1] 则不直建，回退 SU FromContours 放样。
    def _tri_area2(t):
        (x1, y1, _), (x2, y2, _), (x3, y3, _) = t
        return abs((x2 - x1) * (y3 - y1) - (x3 - x1) * (y2 - y1)) / 2.0
    direct_ok = 0
    fallback = []
    for s in surfaces:
        if s.get("contours") and len(s["contours"]) >= 2:
            tris = _contours_to_triangles(s["contours"])
            bd = s.get("boundary", [])
            cov = 1.0
            if len(bd) >= 3:
                pa = Polygon([q[:2] for q in bd]).buffer(0).area
                if pa > 0:
                    cov = sum(_tri_area2(t) for t in tris) / pa
            if 0.9 <= cov <= 1.1:
                s["triangles"] = tris
                direct_ok += 1
            else:
                fallback.append("%s(覆盖%.0f%%)" % (s["name"], cov * 100))
    if fallback:
        processing.append({"face": "-", "type": "复杂面回退SU放样",
                           "detail": "以下面等高线非横截线型（同一标高多条交线），直建三角形会溢出，"
                                     "仍交 SU「根据等高线创建」放样：" + "、".join(fallback)})
    return surfaces, processing


def analyze_distortion(surfaces):
    """标注可疑面：不静默修改几何。"""
    for s in surfaces:
        flags = []
        if s.get("serpentine"):
            flags.append({"type": "坡度推算标高", "detail": "图形内无标高数字，低端=0按坡度×段长推算（假设）"})
        elif s.get("assumed"):
            flags.append({"type": "共线传播标高", "detail": "部分等高线标高由共线传播继承，非紧邻文字标注"})
        if s.get("kind") == "fold-tri":
            flags.append({"type": "折叠块内网格曲面", "detail": "斜标高线使块内不共面（偏离 %.2fmm），"
                          "用三角网格承载曲面，各顶点标高=圈点标高（几何加工）" %
                          s.get("coplanar_dev_mm", 0)})
        elif "非共面三角化" in s.get("source", []):
            flags.append({"type": "非共面三角化", "detail": "共线锚点标高严格保留，非共面子面已三角化（偏离 %.2fmm）" %
                          s.get("coplanar_dev_mm", 0)})
        elif s.get("coplanar_dev_mm", 0) > 0.01:
            flags.append({"type": "曲面平面化", "detail": "顶点偏离 %.2fmm，已投影到最小二乘平面" %
                          s["coplanar_dev_mm"]})
        if s["kind"] == "flat":
            flags.append({"type": "无标高依据", "detail": "图形内无标高文字/等高线，按 z=0 平面"})
        s["distortion_flags"] = flags
        s["distorted"] = bool(flags)
    return [{"face": s["name"], **f} for s in surfaces for f in s["distortion_flags"]]


# ---------- 4. 生成 SKP ----------
RUBY_TEMPLATE = """# encoding: UTF-8
require 'json'
begin
  data = JSON.parse(File.read("%s"))
  path = "%s"
  status = "%s"
  mdl = Sketchup.active_model
  mdl.entities.clear! if mdl.entities.size > 0
  begin
    opts = mdl.options['UnitsOptions']
    opts['LengthUnit'] = 4  if opts
  rescue
  end
  # 颜色表
  color_of = lambda do |s|
    if s['distorted']
      [220, 70, 70]
    else
      case s['kind']
      when 'contour-cut' then [90, 170, 120]
      when 'fc-tin' then [200, 120, 70]
      else [190, 190, 190]
      end
    end
  end
  mat_of = lambda do |s|
    col = color_of.call(s)
    mat_name = s['distorted'] ? 'S_DISTORT' : ('S_' + s['kind'])
    mat = mdl.materials[mat_name] || mdl.materials.add(mat_name)
    mat.color = Sketchup::Color.new(col[0], col[1], col[2])
    mat
  end
  data.each do |s|
    faces = []
    center = nil
    if s['triangles'] && s['triangles'].size > 0
      # 用户 2026-12-21 21:39：不用 SU 命令，直接用等高线生成的三角形建 TIN。
      # 三角形在 Python 端已按等高线端点顺序归一化 + 四边形剖分生成，天然落在边界内。
      grp = mdl.entities.add_group
      grp.name = s['name']
      mat = mat_of.call(s)
      s['triangles'].each do |tri|
        begin
          p3 = tri.map { |q| Geom::Point3d.new(q[0], q[1], q[2]) }
          f = grp.entities.add_face(p3[0], p3[1], p3[2])
          if f
            f.material = mat
            f.back_material = mat
            faces << f
          end
        rescue
        end
      end
      # 边线柔化：相邻三角形公共边设为平滑，消除三角面拼接的硬折痕
      grp.entities.grep(Sketchup::Edge).each do |e|
        begin
          e.soft = true
          e.smooth = true
        rescue
        end
      end
      # 原始闭合边界的全部展开点用直线连成边线，保留圆弧密集点与凹口台阶细节
      if s['boundary'] && s['boundary'].size >= 2
        bp = s['boundary'].map { |q| Geom::Point3d.new(q[0], q[1], q[2]) }
        (0...bp.size).each do |bi|
          grp.entities.add_line(bp[bi], bp[(bi + 1) %% bp.size]) rescue nil
        end
      end
      center = grp.bounds.center
    elsif s['contours'] && s['contours'].size >= 2
      # 复杂面回退：等高线非横截线型（同一标高多条交线），直建三角形会溢出，
      # 仍交 SU 原生「根据等高线创建」放样 + 外溢面裁剪。
      tmp_edges = []
      s['contours'].each do |line|
        pts = line.map { |p| Geom::Point3d.new(p[0], p[1], p[2]) }
        (0...(pts.size - 1)).each do |i|
          e = mdl.entities.add_line(pts[i], pts[i + 1]) rescue nil
          tmp_edges << e if e
        end
      end
      before = mdl.entities.grep(Sketchup::Group).size
      mdl.selection.clear
      mdl.selection.add(tmp_edges) if tmp_edges.size > 0
      begin
        tool = Sketchup::SandboxTools::FromContoursTool.new
        tool.activate
        tool.CreateTerrain
      rescue
      end
      mdl.selection.clear
      newgrp = mdl.entities.grep(Sketchup::Group)[before..-1] || []
      if newgrp.size > 0
        grp = newgrp[0]
        grp.name = s['name']
        mat = mat_of.call(s)
        grp.entities.grep(Sketchup::Face).each do |f|
          f.material = mat
          f.back_material = mat
        end
        bedges = []
        if s['boundary'] && s['boundary'].size >= 2
          bp = s['boundary'].map { |q| Geom::Point3d.new(q[0], q[1], q[2]) }
          (0...bp.size).each do |bi|
            e = grp.entities.add_line(bp[bi], bp[(bi + 1) %% bp.size]) rescue nil
            bedges << e if e
          end
        end
        if s['boundary'] && s['boundary'].size >= 3
          poly = s['boundary'].map { |q| [q[0], q[1]] }
          inside_poly = lambda do |px, py|
            ins = false
            j = poly.size - 1
            (0...poly.size).each do |i|
              xi, yi = poly[i][0], poly[i][1]
              xj, yj = poly[j][0], poly[j][1]
              if ((yi > py) != (yj > py)) && (px < (xj - xi) * (py - yi) / (yj - yi) + xi)
                ins = !ins
              end
              j = i
            end
            ins
          end
          dist_poly = lambda do |px, py|
            best = 1.0e9
            j = poly.size - 1
            (0...poly.size).each do |i|
              x1, y1 = poly[i][0], poly[i][1]
              x2, y2 = poly[j][0], poly[j][1]
              dx, dy = x2 - x1, y2 - y1
              l2 = dx * dx + dy * dy
              t = l2 > 0 ? ((px - x1) * dx + (py - y1) * dy) / l2 : 0.0
              t = [[t, 0.0].max, 1.0].min
              cx, cy = x1 + t * dx, y1 + t * dy
              d = Math.sqrt((px - cx) ** 2 + (py - cy) ** 2)
              best = d if d < best
              j = i
            end
            best
          end
          kill = []
          grp.entities.grep(Sketchup::Face).each do |f|
            vs = f.vertices
            next if vs.empty?
            cx = vs.sum { |v| v.position.x } / vs.size
            cy = vs.sum { |v| v.position.y } / vs.size
            next if inside_poly.call(cx, cy)
            next if dist_poly.call(cx, cy) <= 0.5
            kill << f
          end
          kill.each { |f| f.erase! rescue nil }
          grp.entities.grep(Sketchup::Edge).each do |e|
            next if bedges.include?(e)
            e.erase! rescue nil if e.faces.empty?
          end
        end
        faces = grp.entities.grep(Sketchup::Face)
        center = grp.bounds.center
        newgrp[1..-1].each { |g| g.erase! rescue nil }
      end
      tmp_edges.each { |e| e.erase! rescue nil }
    elsif s['points_m'] && s['points_m'].size > 0
      # 等高面/多边形：直接建单面
      grp = mdl.entities.add_group
      grp.name = s['name']
      pts = s['points_m'].map { |p| Geom::Point3d.new(p[0], p[1], p[2]) }
      if s['faces'] && s['faces'].size > 0
        s['faces'].each do |tri|
          begin
            f = grp.entities.add_face(pts[tri[0]], pts[tri[1]], pts[tri[2]])
            faces << f if f
          rescue
          end
        end
        grp.entities.grep(Sketchup::Edge).each do |e|
          begin
            e.soft = true
            e.smooth = true
          rescue
          end
        end
      else
        face = grp.entities.add_face(pts)
        faces << face if face
      end
      mat = mat_of.call(s)
      faces.each do |f|
        f.material = mat
        f.back_material = mat
      end
      cx = pts.reduce(0.0) { |a, p| a + p.x } / pts.size
      cy = pts.reduce(0.0) { |a, p| a + p.y } / pts.size
      cz = pts.reduce(0.0) { |a, p| a + p.z } / pts.size
      center = Geom::Point3d.new(cx, cy, cz)
    end
    next if faces.empty?
  end
  mdl.save(path)
  File.write(status, 'OK')
rescue Exception => e
  File.write("%s", 'ERR: ' + e.message)
end
"""


def find_sketchup():
    for pat in SKETCHUP_GLOBS:
        hits = sorted(glob.glob(pat))
        if hits:
            return hits[0]
    return None


def make_skp(surfaces, out_dir):
    exe = find_sketchup()
    if not exe:
        raise RuntimeError("未找到 SketchUp.exe")
    tmp = tempfile.mkdtemp(prefix="slope2su_su_")
    json_path = os.path.join(tmp, "model.json")
    rb_path = os.path.join(tmp, "build.rb")
    status_path = os.path.join(tmp, "status.txt")
    err_path = os.path.join(tmp, "error.txt")
    final_skp = os.path.join(out_dir, "坡度模型.skp")
    # 生成到全新临时文件；后者被占用时（预览/资源管理器持有句柄）改用带时间戳的新文件名，
    # 避免删除/覆盖被占用文件（沙箱删除管控 + WinError 32）。
    skp_path = os.path.join(tmp, "坡度模型.skp")
    with open(json_path, "w", encoding="utf-8") as f:
        json.dump(surfaces, f, ensure_ascii=False, indent=2)
    with open(rb_path, "w", encoding="utf-8") as f:
        f.write(RUBY_TEMPLATE % (json_path.replace("\\", "/"),
                                 skp_path.replace("\\", "/"),
                                 status_path.replace("\\", "/"),
                                 err_path.replace("\\", "/")))
    log = os.path.join(out_dir, "sketchup.log")
    with open(log, "wb") as lf:
        proc = subprocess.Popen([exe, "-RubyStartup", rb_path], stdout=lf, stderr=lf)
        deadline = time.time() + 150
        while time.time() < deadline:
            if os.path.exists(status_path) or os.path.exists(err_path):
                break
            if proc.poll() is not None:
                break
            time.sleep(0.5)
        time.sleep(1)
        subprocess.run(["taskkill", "/F", "/T", "/PID", str(proc.pid)],
                       capture_output=True)
    if os.path.exists(err_path):
        raise RuntimeError("SketchUp 脚本错误：" + open(err_path, encoding="utf-8").read())
    if not os.path.exists(status_path):
        raise RuntimeError("SketchUp 脚本未执行完成（可能停在欢迎界面），未生成 .skp")
    if not os.path.exists(skp_path):
        raise RuntimeError("未生成 .skp，请查看 " + log)
    # 等 SU 完全释放文件句柄后复制（taskkill 后子进程可能短暂仍持有）
    import shutil as _sh
    last_err = None
    for attempt in range(12):
        try:
            _sh.copyfile(skp_path, final_skp)   # 复制到目标（覆盖内容，不需移动源文件）
            return final_skp
        except PermissionError as e:
            last_err = e
            time.sleep(1)
    alt = os.path.join(out_dir, "坡度模型_%s.skp" % time.strftime("%H%M%S"))
    try:
        _sh.copyfile(skp_path, alt)
        return alt
    except PermissionError:
        raise RuntimeError("无法写入 SKP（源文件被占用）：%s" % last_err)


# ---------- 主流程 ----------
def main():
    ap = argparse.ArgumentParser(description="CAD 坡道图层 -> SketchUp 坡度模型")
    ap.add_argument("dwg", help="DWG / DXF 路径")
    ap.add_argument("--out", default=os.path.join(os.path.dirname(os.path.abspath(__file__)), "out"))
    args = ap.parse_args()
    os.makedirs(args.out, exist_ok=True)

    dxf = os.path.join(args.out, "input.dxf")
    print("[1/5] DWG -> DXF")
    dwg_to_dxf(args.dwg, dxf)

    print("[2/5] 解析图层、文字、箭头")
    doc = ezdxf.readfile(dxf)
    slopes = parse_slope_polygons(doc)
    elev_texts, grades = parse_texts(doc)
    arrows = parse_arrows(doc)
    contours = parse_contours(doc, elev_texts)
    print("      含坡图层闭合图形 %d，标高文字 %d，坡度文字 %d，箭头 %d，等高线 %d" %
          (len(slopes), len(elev_texts), len(grades), len(arrows), len(contours)))

    print("[3/5] 等高线切割建模 + 失真标注")
    surfaces, processing = build_model(slopes, contours, elev_texts, grades, arrows, doc=doc)
    distortions = analyze_distortion(surfaces)
    print("      子面 %d，加工记录 %d，失真标注 %d 处" %
          (len(surfaces), len(processing), len(distortions)))

    print("[4/5] 生成 model.json")
    report = {
        "input": os.path.abspath(args.dwg),
        "rules": {
            "R1_model_layer": "只建模图层名含「坡」字的图层闭合线（本次=坡道）；0图层外层PL仅圈定范围，标高图层为等高线，均不建模",
            "R2_elev": "标高文字+标高图层等高线；文字所在等高线整条同标高",
            "R3_cut": "用等高线切割坡道图形，顶点按到相邻等高线距离插值",
            "R4_collinear": "无紧邻文字的等高线从同竖线/横线已知标高带继承标高（共线传播）",
            "R5_slope_check": "有标高数字的图形，坡度文字（上X%）只校验两端标高差/跨度是否≈坡度，不作为定标高依据",
            "R6_collinear_priority": "等高线上顶点标高为硬约束严格保留，非共面折叠坡面三角化（共线标高一致），顶点密集曲线面才投影",
            "R7_serpentine": "无标高数字的S形带状道路：低端=0，横截线分段，按坡度×段长累计标高，末端平推（assumed）",
        },
        "unit_scale_m": UNIT_SCALE,
        "layers": {
            "modeled": [SLOPE_LAYER_KEY + "（图层名含坡字）"],
            "contour": CONTour_LAYER_NAME,
            "ignored": ["0（外层PL/文字/HATCH）", "Defpoints", "PUB_TEXT"],
        },
        "surfaces": surfaces,
        "distortions": distortions,
        "processing": processing,
    }
    with open(os.path.join(args.out, "model.json"), "w", encoding="utf-8") as f:
        json.dump(report, f, ensure_ascii=False, indent=2)

    print("[5/5] SketchUp 2021 生成 .skp")
    skp = make_skp(surfaces, args.out)
    print("完成：%s" % skp)
    for s in surfaces:
        tag = "坡度推算" if s.get("serpentine") else ("共线" if s["assumed"] else "")
        print("  %-12s %-12s z=%.3f~%.3f  %s" %
              (s["name"], s["kind"], s["z0"], s["z1"],
               tag + ("失真" if s["distorted"] else "实测")))


if __name__ == "__main__":
    main()
