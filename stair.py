# -*- coding: utf-8 -*-
"""楼梯建模零件 · 纯几何入口（供桌面程序融入主模型调用）。

从含「楼梯」图层的 DXF 生成阶梯四边形面（水平踏面 + 竖直踢面），
与坡度零件 slope/slope_api.py 的 compute_slope_geometry 同风格：
只算几何、不启动 SketchUp、不落盘，返回米为单位的四边形面。

用户确定的建模规则（2026-12-22 最终版，勿改）：
  1. 含「楼梯」图层才启动；只建楼梯图层的内容（标高图层只读标高，不出几何）。
  2. 楼梯图层里每个闭合矩形 = 一个独立梯段，各自建模。
  3. 走向轴 = 边线方向 = 段头线与段尾线之间的连线（2026-12-22 用户最终规则，与坡度同构）：
     段头线/段尾线 = 标高图层里的横截线（不是矩形短边，也不是"长边"）；
     边线 = 连接段头线与段尾线的两条线，楼梯沿边线走。
       - 横截线竖直 → 边线水平 → 走向沿 x
       - 横截线水平 → 边线竖直 → 走向沿 y
       - 横截线是斜线 → 斜梯段：用局部坐标系（u=边线走向、v=横截线宽度）铺踏步
     标高文字定哪端是段头（低）、哪端是段尾（高），并给出高差定级数；不参与定轴。
     绝不按"矩形长边"定轴——那会让横截线水平的梯段方向判反。
  4. 级数确定（2026-12-22 19:52 用户追加规则，轴对齐段与斜梯段同法则）：
     缺段头/段尾任一端标高，或高差 ≤ 0 → 跳过该梯段并报错。
     两端标高齐全时：n_h = ceil(高差 ÷ 150mm)（小数进位）；
       - 若 n_h × 300mm > 平面距离（放不下）→ n = floor(平面距离 ÷ 300mm)；
       - 若 n_h × 300mm ≤ 平面距离（放得下）→ n = n_h。
  5. 踏面：前 n-1 级各 300mm，平面余量并到最后一级踏面。
     踢面（2026-12-22 20:05 用户追加规则）：前 n-1 级固定 150mm；
     最后一级 = 高差 − 150mm×(n−1)（不取整 150mm，把 n×150 超出或不足高差的部分全由末级吸收），
     因此实际总高严格等于标注高差。几何只在梯段矩形范围内生成，绝不超出楼梯范围。
  6. 单位约定（与坡度一致）：平面单位由界面选、默认 mm（unit_scale=0.001）；
     标高文字恒按米；z 只取标高米值，不乘平面单位。
  7. 结果里如实给出 elev_gap_m（按规则 5 通常≈0），便于反推。

用法：
    from stair import compute_stair_geometry
    r = compute_stair_geometry(dxf_path)
    if r["ok"]:
        for s in r["surfaces"]:
            model["elements"].append(make_mesh(s["quads"], "楼梯"))

自检：直接运行  python stair.py  （内置双梯段合成图纸，不依赖桌面文件）。
"""
import math
import os
import re
import sys

import ezdxf

# ---- 建模参数（用户定，勿改）----
STAIR_LAYER_KEY = "楼梯"      # 图层名包含此字样即视为楼梯图层
ELEV_LAYER_KEY = "标高"       # 标高文字所在图层
RISE_MM = 150.0               # 每步固定高（用户定：固定 150mm）
TREAD_MM = 300.0              # 标准踏面宽（步数按此取整，余量并末级）
UNIT_SCALE = 0.001            # 图纸单位 → 米，默认 mm
PLAN_TOL_M = 0.001            # 平面距离容差 1mm（CAD 坐标带小数时，整数级踏面刚好放得下）
SLAB_THICK_M = 0.150          # 梯板底面下沉 150mm（侧面封面封到此底面）


def _no_log(msg):
    pass


def _face(a, b, c, d):
    """矩形四点 → 一个四边形面（点列表）。"""
    return [a, b, c, d]


def _closing_quads(steps, z_low):
    """给一个梯段补闭合壳体：两侧阶梯封板 + 下沉 150mm 底面 + 前后端竖面。

    steps: [(tread, riser), ...]，每级踏面/踢面均为 4 点，点序约定：
      tread[0]=(u0,w0,z2), tread[1]=(u1,w0,z2), tread[2]=(u1,w1,z2), tread[3]=(u0,w1,z2)
      riser[0]=(u0,w0,z),  riser[1]=(u0,w0,z2), riser[2]=(u0,w1,z2), riser[3]=(u0,w1,z)
    轴对齐段与斜梯段生成顺序一致，故本函数对两者通用，全部输出 4 点四边形。
    底面 z_bottom = z_low - SLAB_THICK_M，侧封板与前后端竖面均封到该底面；
    低端 z_low→第 1 级踏面已由第 1 级踢面覆盖，故低端竖面只补 z_bottom→z_low 的板厚段。
    """
    if not steps:
        return []
    z_bottom = z_low - SLAB_THICK_M
    quads = []
    for tread, riser in steps:
        a0, a1 = riser[0], tread[1]     # w0 侧：u0、u1 平面坐标
        b0, b1 = riser[3], tread[2]     # w1 侧
        z2 = tread[1][2]                # 本级踏面标高
        # 两侧阶梯封板（每级一个四边形，从 z_bottom 到本级踏面，拼成完整锯齿形侧面）
        quads.append(_face((a0[0], a0[1], z_bottom), (a1[0], a1[1], z_bottom),
                           (a1[0], a1[1], z2), (a0[0], a0[1], z2)))
        quads.append(_face((b0[0], b0[1], z_bottom), (b0[0], b0[1], z2),
                           (b1[0], b1[1], z2), (b1[0], b1[1], z_bottom)))
    # 底面：整个梯段下方 z=z_bottom 的水平面
    s0, s1 = steps[0][1][0], steps[0][1][3]
    e0, e1 = steps[-1][0][1], steps[-1][0][2]
    quads.append(_face((s0[0], s0[1], z_bottom), (s1[0], s1[1], z_bottom),
                       (e1[0], e1[1], z_bottom), (e0[0], e0[1], z_bottom)))
    # 低端板厚竖面：z_bottom → z_low（其上 z_low → 第 1 级踏面由第 1 级踢面覆盖）
    quads.append(_face((s0[0], s0[1], z_bottom), (s0[0], s0[1], z_low),
                       (s1[0], s1[1], z_low), (s1[0], s1[1], z_bottom)))
    # 高端后端竖面：z_bottom → 末级踏面标高
    zh = steps[-1][0][1][2]
    quads.append(_face((e0[0], e0[1], z_bottom), (e1[0], e1[1], z_bottom),
                       (e1[0], e1[1], zh), (e0[0], e0[1], zh)))
    return quads


def _parse_elev(text):
    """从标高文字取米值：'%%P0.000'→0.0，'1.300'→1.3，'4'→4.0。"""
    t = re.sub(r"%%.", "", text or "")
    m = re.search(r"[-+]?\d+(?:\.\d+)?", t)
    return float(m.group()) if m else None


def _decide_steps(span_m, z_low, z_high, say, si, diag=False, reasons=None):
    """按用户 2026-12-22 19:52 规则定级数，轴对齐段与斜梯段共用。

    每级固定 150mm：
      n_h = ceil(高差 ÷ 150mm)（小数进位）
      n_h × 300mm > 平面距离 → 平面放不下，n = floor(平面距离 ÷ 300mm)
      n_h × 300mm ≤ 平面距离 → 放得下，n = n_h
    缺任一端标高或高差 ≤ 0 → 跳过该梯段并报错，返回 None。
    """
    kind = "(斜)" if diag else ""
    if z_low is None or z_high is None:
        msg = "梯段%d%s 缺少段头/段尾两端标高，无法按高差定级数，跳过" % (si, kind)
        say(msg)
        if reasons is not None:
            reasons.append(msg)
        return None
    dh = z_high - z_low
    if dh <= 1e-9:
        msg = ("梯段%d%s 段头段尾高差 %.3fm ≤ 0，无法按每级150mm定级数，跳过"
               % (si, kind, dh))
        say(msg)
        if reasons is not None:
            reasons.append(msg)
        return None
    n_h = max(1, int(math.ceil(dh / 0.150 - 1e-9)))
    need_m = n_h * 0.300
    if need_m > span_m + PLAN_TOL_M:
        n = max(1, int(math.floor((span_m + PLAN_TOL_M) / 0.300)))
        say("梯段%d%s 高差 %.3fm÷150 进位需 %d 级，%d×300=%.3fm > 平面 %.3fm，"
            "平面放不下，按平面定 %d 级"
            % (si, kind, dh, n_h, n_h, need_m, span_m, n))
    else:
        n = n_h
        say("梯段%d%s 高差 %.3fm÷150 进位 %d 级，%d×300=%.3fm ≤ 平面 %.3fm，"
            "按高差定 %d 级"
            % (si, kind, dh, n_h, n_h, need_m, span_m, n))
    return n


def _stair_lines(msp, layer_names):
    """取楼梯图层的直线段（LINE + LWPOLYLINE/POLYLINE 的边），返回端点列表。"""
    segs = []
    for e in msp:
        if e.dxf.layer not in layer_names:
            continue
        t = e.dxftype()
        if t == "LINE":
            s, d = e.dxf.start, e.dxf.end
            segs.append(((s.x, s.y), (d.x, d.y)))
        elif t == "LWPOLYLINE" or t == "POLYLINE":
            pts = list(e.get_points("xy")) if t == "LWPOLYLINE" else \
                  [(v.dxf.location.x, v.dxf.location.y) for v in e.vertices]
            # 楼梯梯段是闭合矩形，首尾相连（忽略 open 标志，保证围成框）
            for a, b in zip(pts, pts[1:] + pts[:1]):
                segs.append((a, b))
    return segs


def _group_rects(segs):
    """按端点连通性把线段分组，每组的包围盒当作一个梯段矩形。

    返回 [(x0, x1, y0, y1), ...]，顺序：先上后下、先左后右（DXF 的 y 向上）。
    线段不足 4 条或包围盒退化者不视为梯段。
    """
    parent = list(range(len(segs)))

    def find(a):
        while parent[a] != a:
            parent[a] = parent[parent[a]]
            a = parent[a]
        return a

    def union(a, b):
        ra, rb = find(a), find(b)
        if ra != rb:
            parent[rb] = ra

    def key(p):
        return (round(float(p[0]), 3), round(float(p[1]), 3))

    ends = {}
    for i, (a, b) in enumerate(segs):
        for p in (a, b):
            k = key(p)
            if k in ends:
                union(i, ends[k])
            else:
                ends[k] = i

    groups = {}
    for i, seg in enumerate(segs):
        groups.setdefault(find(i), []).append(seg)

    rects = []
    for g in groups.values():
        if len(g) < 4:
            continue
        xs = [p[0] for s in g for p in s]
        ys = [p[1] for s in g for p in s]
        x0, x1, y0, y1 = min(xs), max(xs), min(ys), max(ys)
        if x1 - x0 <= 0 or y1 - y0 <= 0:
            continue
        rects.append((x0, x1, y0, y1))
    rects.sort(key=lambda r: (-r[3], r[0]))
    return rects


def _cross_lines(msp, layer_names):
    """取标高图层的横截线（段头线/段尾线），与坡度建模 all_faces_v10.py 同构。

    坡度里"画圈的是段头、段尾"——它们是标高图层里跨越坡面的横截线；
    楼梯照此：标高图层里与梯段矩形某条对边共线的直线 = 段头/段尾线。
    返回 [(a, b), ...]（图纸单位）。
    """
    out = []
    for e in msp:
        if e.dxf.layer not in layer_names:
            continue
        if e.dxftype() == "LINE":
            a = (float(e.dxf.start.x), float(e.dxf.start.y))
            b = (float(e.dxf.end.x), float(e.dxf.end.y))
            out.append((a, b))
    return out


def _cross_axis(rect, crosses, tol=40.0):
    """由与梯段矩形对边共线的横截线（段头/段尾线）定走向轴。

    规则（用户 2026-12-22 最终定义）：边线 = 段头线与段尾线之间的连线。
    横截线（段头/段尾线）跨越梯段宽度，边线垂直于它：
      - 横截线是竖线（x 相近）→ 边线水平 → 走向沿 x
      - 横截线是横线（y 相近）→ 边线竖直 → 走向沿 y
    2026-12-23 用户追加（容差 tol=40mm 不变）：横截线的两端必须分别落在
    当前梯段的两条对边（两侧边线）上才算数；只碰到一条边、另一端伸到
    梯段外的相邻对象线（如底边下方接出的竖线）不参与定轴。
    返回 ("x"|"y", 匹配的横截线条数)。找不到共线横截线时返回 (None, 0)，
    调用方需据实报错，绝不改用"矩形长边"猜测（那是被明确否决的做法）。
    """
    x0, x1, y0, y1 = rect
    vert = horiz = 0
    for a, b in crosses:
        dx, dy = abs(b[0] - a[0]), abs(b[1] - a[1])
        if max(dx, dy) < tol:          # 太短，非横截线
            continue
        if dx <= tol:
            # 竖线：两端分别落在矩形的上下两条边线 y0/y1 上（容差 tol），
            # 且 x 落在左右边线 x0/x1 附近（= 梯段两侧边线）。
            on_two_sides = ((abs(a[1] - y0) <= tol and abs(b[1] - y1) <= tol) or
                            (abs(a[1] - y1) <= tol and abs(b[1] - y0) <= tol))
            if on_two_sides and (abs(a[0] - x0) <= tol or abs(a[0] - x1) <= tol):
                vert += 1
        elif dy <= tol:
            # 横线：两端分别落在矩形的左右两条边线 x0/x1 上（容差 tol），
            # 且 y 落在上下边线 y0/y1 附近。
            on_two_sides = ((abs(a[0] - x0) <= tol and abs(b[0] - x1) <= tol) or
                            (abs(a[0] - x1) <= tol and abs(b[0] - x0) <= tol))
            if on_two_sides and (abs(a[1] - y0) <= tol or abs(a[1] - y1) <= tol):
                horiz += 1
    if vert and not horiz:
        return "x", vert            # 横截线竖直 → 边线(走向)沿 x
    if horiz and not vert:
        return "y", horiz           # 横截线水平 → 边线(走向)沿 y
    return None, max(vert, horiz)


def _diag_frame(rect, crosses, elevs, tol=40.0):
    """斜梯段：由两条斜横截线（段头/段尾线）建立局部坐标系。

    当 _cross_axis 返回 None（横截线既非横也非竖）时调用。
    返回 dict：
      p0   低端横截线中点 (x,y)（图纸单位），作为局部原点
      u    走向单位向量（垂直横截线，低端→高端）
      v    宽度单位向量（沿横截线）
      span 边线长度（两横截线中点间距，图纸单位）
      width 横截线长度（图纸单位）
      z_low/z_high 两端标高（米），单端时 z_high=None
    找不到两条平行斜横截线时返回 None。
    """
    x0, x1, y0, y1 = rect
    # 1) 找与梯段相关的斜横截线：斜率明显、且落在矩形 bbox 内（含外扩）
    mx0, mx1 = x0 - tol, x1 + tol
    my0, my1 = y0 - tol, y1 + tol

    def _edge_ids(pt):
        """点落在矩形哪条边线上（容差 tol）；返回边编号集合（角点可能属两条边）。"""
        px, py = pt[0], pt[1]
        ids = set()
        if x0 - tol <= px <= x1 + tol:
            if abs(py - y0) <= tol:
                ids.add("b")
            if abs(py - y1) <= tol:
                ids.add("t")
        if y0 - tol <= py <= y1 + tol:
            if abs(px - x0) <= tol:
                ids.add("l")
            if abs(px - x1) <= tol:
                ids.add("r")
        return ids

    diag = []
    for a, b in crosses:
        dx, dy = b[0] - a[0], b[1] - a[1]
        if abs(dx) <= tol or abs(dy) <= tol:   # 横/竖线不归斜梯段处理（方向可能为负，取绝对值）
            continue
        # 2026-12-23 追加：斜横截线两端也要落在当前梯段的边线上，
        # 且两端分别落在两条不同边，才作为该梯段的段头/段尾线。
        ea, eb = _edge_ids(a), _edge_ids(b)
        if not (ea and eb and any(i != j for i in ea for j in eb)):
            continue
        mid = ((a[0] + b[0]) / 2, (a[1] + b[1]) / 2)
        if not (mx0 <= mid[0] <= mx1 and my0 <= mid[1] <= my1):
            continue
        length = math.hypot(dx, dy)
        diag.append({"a": a, "b": b, "mid": mid, "len": length,
                     "d": (dx / length, dy / length)})
    if len(diag) < 2:
        return None

    # 2) 取方向最平行的一对（|点积|≈1，方向可能相反）
    best = None
    for i in range(len(diag)):
        for j in range(i + 1, len(diag)):
            d1, d2 = diag[i]["d"], diag[j]["d"]
            dot = abs(d1[0] * d2[0] + d1[1] * d2[1])
            if best is None or dot > best[0]:
                best = (dot, diag[i], diag[j])
    if best is None or best[0] < 0.98:
        return None
    _, c1, c2 = best

    # 3) 两端标高：各取最靠近该横截线中点的标高文字
    def elev_of(c):
        cand = [e for e in elevs
                if math.hypot(e[0] - c["mid"][0], e[1] - c["mid"][1])
                <= max(c["len"] * 0.9, 1000)]
        return min(cand, key=lambda e: math.hypot(e[0] - c["mid"][0],
                                                  e[1] - c["mid"][1]))[2] if cand else None
    z1, z2 = elev_of(c1), elev_of(c2)
    if z1 is None and z2 is None:
        return None

    # 4) 定低端（段头）：标高小者为低端；单端时以有标高者为低端
    if z1 is not None and z2 is not None:
        low, high = (c1, c2) if z1 <= z2 else (c2, c1)
        z_low, z_high = min(z1, z2), max(z1, z2)
    elif z1 is not None:
        low, high, z_low, z_high = c1, c2, z1, None
    else:
        low, high, z_low, z_high = c2, c1, z2, None

    # 5) 局部坐标系：v 沿横截线（宽度，从 low_a 指向 low_b），u 垂直横截线（走向，低→高）。
    #    原点取横截线端点 low_a（不是中点）——保证几何严格贴着这条段头线，
    #    不受横截线记录方向正负的影响（中点±W/2 会因 v 翻转把踏步建到斜框外）。
    la, lb = low["a"], low["b"]
    v = ((lb[0] - la[0]) / low["len"], (lb[1] - la[1]) / low["len"])
    u = (-v[1], v[0])
    # 校正 u 方向：指向高端中点
    hx, hy = high["mid"][0] - low["mid"][0], high["mid"][1] - low["mid"][1]
    if u[0] * hx + u[1] * hy < 0:
        u = (-u[0], -u[1])
    return {"p0": la, "u": u, "v": v,
            "span": math.hypot(hx, hy), "width": low["len"],
            "z_low": z_low, "z_high": z_high}


def _build_diag_segment(r, say, si, frame, unit_scale):
    """把斜梯段按局部坐标系铺踏步，结果追加到 r["surfaces"] / r["segments"]。

    局部坐标：p0 为低端横截线端点 a；u 沿边线（走向，低→高）；v 沿横截线（a→b，宽度）。
    踏面 = u×v 平面平行四边形，宽度沿 v ∈ [0, +W]；踢面竖直。
    步数按高差/平面双规则确定（_decide_steps），与轴对齐段同法则；
    踏面余量并末级；踢面前 n-1 级 150mm，末级吸收高差超出/不足部分。
    """
    p0, u, v = frame["p0"], frame["u"], frame["v"]
    span_mm, width_mm = frame["span"], frame["width"]
    z_low, z_high = frame["z_low"], frame["z_high"]

    span_m = span_mm * unit_scale
    n = _decide_steps(span_m, z_low, z_high, say, si, diag=True,
                      reasons=r.get("skipped"))
    if n is None:
        return
    tread_last = span_m - 0.300 * (n - 1)
    if tread_last <= 0:
        tread_last = span_m / n   # 兜底（理论上不该发生）
    riser_last = (z_high - z_low) - 0.150 * (n - 1)
    if riser_last <= 0:
        riser_last = 0.150        # 兜底（理论上不该发生）

    def pt(s_mm, w_mm, z):
        """局部 (沿u距离s, 沿v偏移w, 标高z米) → 米制三维点。"""
        x = p0[0] + u[0] * s_mm + v[0] * w_mm
        y = p0[1] + u[1] * s_mm + v[1] * w_mm
        return (x * unit_scale, y * unit_scale, z)

    steps = []
    z = z_low
    s_mm = 0.0
    for i in range(n):
        tre = 0.300 if i < n - 1 else tread_last
        ris = 0.150 if i < n - 1 else riser_last
        tre_mm = tre / unit_scale
        z2 = (z_high if i == n - 1 else z + ris)
        # 踏面（水平平行四边形），宽度沿 v ∈ [0, W]，严格贴着段头线两端
        a = pt(s_mm, 0.0, z2)
        b = pt(s_mm + tre_mm, 0.0, z2)
        c = pt(s_mm + tre_mm, width_mm, z2)
        d = pt(s_mm, width_mm, z2)
        tread = _face(a, b, c, d)
        # 踢面（竖直，在起始端 s_mm 处）
        e0 = pt(s_mm, 0.0, z)
        e1 = pt(s_mm, 0.0, z2)
        e2 = pt(s_mm, width_mm, z2)
        e3 = pt(s_mm, width_mm, z)
        riser = _face(e0, e1, e2, e3)
        note = "踏面%.0fmm 踢面%.0fmm%s" % (
            tre * 1000, ris * 1000, "（末级并入余量）" if i == n - 1 else "")
        r["surfaces"].append({
            "name": "梯段%d-踏步%02d" % (si, i + 1),
            "quads": [tread, riser], "note": note,
            "z0": round(z, 4), "z1": round(z2, 4), "segment": si,
        })
        steps.append((tread, riser))
        say("梯段%d(斜) 踏步%02d 踏面%.0f 踢面%.0f z=%.3f→%.3f"
            % (si, i + 1, tre * 1000, ris * 1000, z, z2))
        s_mm += tre_mm
        z = z2

    r["surfaces"].append({
        "name": "梯段%d-侧面封板" % si,
        "quads": _closing_quads(steps, z_low),
        "note": "两侧阶梯封面 + 底面下沉150mm + 前后端竖面",
        "segment": si,
    })

    elev_gap = (z - z_high) if z_high is not None else None
    seg = {
        "index": si, "steps": n, "plan_m": round(span_m, 4),
        "tread_last_mm": round(tread_last * 1000, 1),
        "riser_last_mm": round(riser_last * 1000, 1),
        "z_low": z_low, "z_high": z_high, "z_top": round(z, 4),
        "elev_gap_m": round(elev_gap, 4) if elev_gap is not None else None,
        "axis": "diag", "single_elev": False, "cross_lines": 2,
    }
    r["segments"].append(seg)
    gap_note = "标注总高 %.3fm（偏差 %+.3fm）" % (z_high, elev_gap)
    say("梯段%d(斜)：%d 级，边线 %.3fm，宽 %.3fm，低端 %.3fm，%s"
        % (si, n, span_m, width_mm * unit_scale, z_low, gap_note))


def _elev_texts(msp, layer_names):
    """取标高文字：优先标高图层；没有则取所有形似标高的 TEXT。"""
    out = []
    for e in msp.query("TEXT"):
        if e.dxf.layer in layer_names:
            v = _parse_elev(e.dxf.text)
            if v is not None:
                out.append((e.dxf.insert.x, e.dxf.insert.y, v))
    return out


# 标高文字与梯段的关联范围（2026-12-23 用户定，单位 mm）：
# 文字须落在梯段宽度带外扩 300mm 内，且沿走向方向距最近端边不超过 2m。
ELEV_ASSOC_BAND_MM = 300.0
ELEV_ASSOC_END_MM = 2000.0


def _rect_elevs(rect, elevs, axis=None, unit_scale=UNIT_SCALE):
    """取与该梯段关联的标高文字（2026-12-23 扩大范围）。

    - axis="x"：走向 x、宽度方向 y；文字 y 须在 [y0-300mm, y1+300mm]，
      且 x 距矩形端边 ≤ 2m。
    - axis="y"：走向 y、宽度方向 x；文字 x 须在 [x0-300mm, x1+300mm]，
      且 y 距矩形端边 ≤ 2m。
    - axis 未知时退回旧口径（包围盒外扩 20%）。
    """
    x0, x1, y0, y1 = rect
    if axis in ("x", "y"):
        band = ELEV_ASSOC_BAND_MM * 0.001 / unit_scale
        reach = ELEV_ASSOC_END_MM * 0.001 / unit_scale
        if axis == "x":
            return [e for e in elevs
                    if y0 - band <= e[1] <= y1 + band
                    and x0 - reach <= e[0] <= x1 + reach]
        return [e for e in elevs
                if x0 - band <= e[0] <= x1 + band
                and y0 - reach <= e[1] <= y1 + reach]
    mx = (x1 - x0) * 0.2
    my = (y1 - y0) * 0.2
    return [e for e in elevs
            if x0 - mx <= e[0] <= x1 + mx and y0 - my <= e[1] <= y1 + my]


def compute_stair_geometry(dxf_path, unit_scale=UNIT_SCALE, progress=None):
    """只算楼梯阶梯四边形面几何，不启动 SU、不生成任何独立文件。

    dxf_path   : 输入 DXF（含「楼梯」图层 + 标高文字）
    unit_scale : 图纸 1 单位 = 多少米（默认 0.001，即 mm）
    progress   : 回调 progress(msg)，可为 None

    返回 dict：ok / surfaces / segments / quads / steps / error
      surfaces : [{name, quads, note, z0, z1, segment}, ...]
      quads    : 米为单位的绝对坐标 [[x,y,z],...]，每个面 4 点，与 src/parser.py 主模型同量纲
      segments : [{index, steps, plan_m, tread_last_mm, z_low, z_high,
                   z_top, elev_gap_m, axis}, ...]  每段摘要（含标高偏差）
    """
    say = progress or _no_log
    r = {"ok": False, "surfaces": [], "segments": [],
         "quads": 0, "steps": 0, "error": "", "skipped": []}
    try:
        dxf = os.path.abspath(dxf_path)
        if not os.path.isfile(dxf):
            r["error"] = "DXF 不存在：" + dxf
            return r
        doc = ezdxf.readfile(dxf)
        msp = doc.modelspace()

        stair_layers = {l.dxf.name for l in doc.layers
                        if STAIR_LAYER_KEY in l.dxf.name}
        elev_layers = {l.dxf.name for l in doc.layers
                       if ELEV_LAYER_KEY in l.dxf.name}
        if not stair_layers:
            r["error"] = "未找到含「%s」的图层" % STAIR_LAYER_KEY
            return r

        segs = _stair_lines(msp, stair_layers)
        rects = _group_rects(segs)
        if not rects:
            r["error"] = "楼梯图层未找到闭合矩形（至少 4 条相连线段围成梯段）"
            return r

        elevs = _elev_texts(msp, elev_layers)
        crosses = _cross_lines(msp, elev_layers)

        for si, rect in enumerate(rects, 1):
            x0, x1, y0, y1 = rect
            # 走向轴 = 边线方向 = 段头/段尾两条横截线之间的连线方向。
            # 绝不按矩形长边猜（用户对 2026-12-22 版本的明确纠正）。
            axis, n_cross = _cross_axis(rect, crosses)
            if axis is None:
                # 斜梯段：横截线是斜线，用局部坐标系铺踏步（u=边线走向、v=横截线宽度）
                frame = _diag_frame(rect, crosses, elevs)
                if frame is None:
                    msg = ("梯段%d 标高图层找不到段头/段尾横截线，"
                           "无法定边线方向，跳过（不用长边猜）" % si)
                    say(msg)
                    r["skipped"].append(msg)
                    continue
                _build_diag_segment(r, say, si, frame, unit_scale)
                continue
            es = _rect_elevs(rect, elevs, axis, unit_scale)
            if len(es) < 2:
                msg = ("梯段%d 无段头/段尾两端标高（仅关联 %d 个），"
                       "无法按高差定级数，跳过" % (si, len(es)))
                say(msg)
                r["skipped"].append(msg)
                continue

            # 走向轴已由横截线（段头/段尾线）定为 axis；边线垂直于横截线。
            # 段头/段尾在边线上的两个端点：
            ends = [x0, x1] if axis == "x" else [y0, y1]
            coord = (lambda e: e[0]) if axis == "x" else (lambda e: e[1])
            w0, w1 = ((y0 * unit_scale, y1 * unit_scale) if axis == "x"
                      else (x0 * unit_scale, x1 * unit_scale))

            # 两端标高：各取距该端最近的文字，低端=段头、高端=段尾。
            # 扩大关联范围后中小梯段两端 2m 带会重叠，两端不能共用同一个
            # 文字：在所有“不同文字对”里选两端距离和最小的一组。
            pair = None
            for ea in es:
                for eb in es:
                    if ea is eb:
                        continue
                    cost = abs(coord(ea) - ends[0]) + abs(coord(eb) - ends[1])
                    if pair is None or cost < pair[0]:
                        pair = (cost, ea, eb)
            if pair is None:
                msg = ("梯段%d 无段头/段尾两端标高（仅关联 %d 个），"
                       "无法按高差定级数，跳过" % (si, len(es)))
                say(msg)
                r["skipped"].append(msg)
                continue
            zs = [pair[1][2], pair[2][2]]
            z_low, z_high = min(zs), max(zs)
            low_end = ends[0] if zs[0] == z_low else ends[1]
            # 从段头（低）向段尾（高）铺：低端在 ends[0] 时方向为 +1
            direction = 1 if ends[0] == low_end else -1

            # 级数由高差与平面距离共同确定（用户 2026-12-22 19:52 规则）
            span_m = (ends[1] - ends[0]) * unit_scale
            n = _decide_steps(span_m, z_low, z_high, say, si,
                              reasons=r["skipped"])
            if n is None:
                continue
            tread_last = span_m - 0.300 * (n - 1)
            if tread_last <= 0:
                tread_last = span_m / n   # 兜底（理论上不该发生）
            riser_last = (z_high - z_low) - 0.150 * (n - 1)
            if riser_last <= 0:
                riser_last = 0.150        # 兜底（理论上不该发生）

            r0 = low_end * unit_scale
            steps = []
            s = 0.0                 # 已走平面距离（米）
            z = z_low
            for i in range(n):
                tre = 0.300 if i < n - 1 else tread_last
                ris = 0.150 if i < n - 1 else riser_last
                u0 = r0 + direction * s
                u1 = r0 + direction * (s + tre)
                z2 = (z_high if i == n - 1 else z + ris)
                if axis == "x":
                    tread = _face((u0, w0, z2), (u1, w0, z2),
                                  (u1, w1, z2), (u0, w1, z2))
                    riser = _face((u0, w0, z), (u0, w0, z2),
                                  (u0, w1, z2), (u0, w1, z))
                else:
                    tread = _face((w0, u0, z2), (w0, u1, z2),
                                  (w1, u1, z2), (w1, u0, z2))
                    riser = _face((w0, u0, z), (w0, u0, z2),
                                  (w1, u0, z2), (w1, u0, z))
                note = "踏面%.0fmm 踢面%.0fmm%s" % (
                    tre * 1000, ris * 1000,
                    "（末级并入余量）" if i == n - 1 else "")
                r["surfaces"].append({
                    "name": "梯段%d-踏步%02d" % (si, i + 1),
                    "quads": [tread, riser],
                    "note": note,
                    "z0": round(z, 4), "z1": round(z2, 4),
                    "segment": si,
                })
                steps.append((tread, riser))
                say("梯段%d 踏步%02d 踏面%.0f 踢面%.0f z=%.3f→%.3f"
                    % (si, i + 1, tre * 1000, ris * 1000, z, z2))
                s += tre
                z = z2

            r["surfaces"].append({
                "name": "梯段%d-侧面封板" % si,
                "quads": _closing_quads(steps, z_low),
                "note": "两侧阶梯封面 + 底面下沉150mm + 前后端竖面",
                "segment": si,
            })

            elev_gap = (z - z_high) if z_high is not None else None
            seg = {
                "index": si, "steps": n, "plan_m": round(span_m, 4),
                "tread_last_mm": round(tread_last * 1000, 1),
                "riser_last_mm": round(riser_last * 1000, 1),
                "z_low": z_low, "z_high": z_high,
                "z_top": round(z, 4),
                "elev_gap_m": round(elev_gap, 4) if elev_gap is not None else None,
                "axis": axis, "single_elev": False,
                "cross_lines": n_cross,   # 定轴依据：匹配的段头/段尾横截线条数
            }
            r["segments"].append(seg)
            gap_note = ("标注总高 %.3fm（偏差 %+.3fm）" % (z_high, elev_gap)) \
                if z_high is not None else "高端标高未知（单端，超出范围忽略）"
            say("梯段%d：%d 级，平面 %.3fm，末级踏面 %.0fmm，"
                "低端 %.3fm，实际总高 %.3fm，%s"
                % (si, n, span_m, tread_last * 1000, z_low, z - z_low, gap_note))

        if not r["surfaces"]:
            r["error"] = ("未生成任何梯段几何：" + "；".join(r["skipped"])
                          if r["skipped"] else "未生成任何梯段几何（标高文字不足）")
            return r
        r["ok"] = True
        r["quads"] = sum(len(x["quads"]) for x in r["surfaces"])
        r["steps"] = sum(g["steps"] for g in r["segments"])
        say("楼梯完成：%d 段，%d 级，%d 四边形面"
            % (len(r["segments"]), r["steps"], r["quads"]))
        return r
    except Exception as e:
        r["error"] = "%s: %s" % (type(e).__name__, e)
        say("楼梯几何计算失败：" + r["error"])
        return r


def _self_test():
    """内置合成图纸自检：验证走向由横截线（段头/段尾线）定、不看长边/文字。"""
    import tempfile
    doc = ezdxf.new("R2010")
    msp = doc.modelspace()
    L, E = "2-楼梯", "标高"
    doc.layers.add(L)
    doc.layers.add(E)

    # 梯段1（下方）：矩形 4110.2(x) × 2069.1(y)；段头/段尾横截线是竖线(左右对边)
    # → 边线水平 → 走向 x
    p1 = [(-142.9, -1182.6), (3967.3, -1182.6),
          (3967.3, -3251.7), (-142.9, -3251.7)]
    for a, b in zip(p1, p1[1:] + p1[:1]):
        msp.add_line(a, b, dxfattribs={"layer": L})
    msp.add_line((-142.9, -1182.6), (-142.9, -3251.7), dxfattribs={"layer": E})
    msp.add_line((3967.3, -1182.6), (3967.3, -3251.7), dxfattribs={"layer": E})
    for txt, pos in [("%%P0.000", (47.1, -1818.1)), ("1.300", (4457.3, -1818.1))]:
        t = msp.add_text(txt, dxfattribs={"layer": E})
        t.dxf.insert = (pos[0], pos[1], 0)

    # 梯段2（上方）：矩形 2400(x) × 2100(y)；段头/段尾横截线是横线(上下对边)
    # → 边线竖直 → 走向 y。关键反例：长边是 x(2400>2100)，但走向必须沿 y，
    # 证明"看横截线不看长边"（旧版按长边定成 x 是错的）。
    p2 = [(731.0, 3312.0), (3131.0, 3312.0),
          (3131.0, 1212.0), (731.0, 1212.0)]
    msp.add_lwpolyline(p2, close=True, dxfattribs={"layer": L})
    msp.add_line((731.0, 3312.0), (3131.0, 3312.0), dxfattribs={"layer": E})
    msp.add_line((731.0, 1212.0), (3131.0, 1212.0), dxfattribs={"layer": E})
    for txt, pos in [("%%P0.000", (1280.0, 816.2)), ("4", (1794.0, 3359.1))]:
        t = msp.add_text(txt, dxfattribs={"layer": E})
        t.dxf.insert = (pos[0], pos[1], 0)

    tmp = os.path.join(tempfile.gettempdir(), "stair_selftest.dxf")
    doc.saveas(tmp)
    res = compute_stair_geometry(tmp)
    os.remove(tmp)

    assert res["ok"], "几何计算失败：" + res["error"]
    assert len(res["segments"]) == 2, "应为 2 段，实为 %d" % len(res["segments"])
    g1, g2 = res["segments"]
    # 排序先上后下 → 段1=上方梯段(2400×2100)，段2=下方梯段(4110×2069)
    assert g1["axis"] == "y" and g2["axis"] == "x", \
        "上方段横截线水平→走向y，下方段横截线竖直→走向x；实为 %s/%s" % (g1["axis"], g2["axis"])
    assert g1["cross_lines"] >= 2 and g2["cross_lines"] >= 2, "每段应匹配到≥2条段头/段尾横截线"
    # 上方段：高差4.0m÷150进位27级，27×300=8.1m>2.1m → 平面定7级
    assert g1["steps"] == 7, "上方段平面受限应7级，实为 %d" % g1["steps"]
    # 下方段：高差1.3m÷150进位9级，9×300=2.7m≤4.1102m → 高差定9级
    assert g2["steps"] == 9, "下方段高差定应9级，实为 %d" % g2["steps"]
    assert res["steps"] == 16, "总步数应为 16，实为 %d" % res["steps"]
    # 32 个踏/踢面 + 两侧阶梯封板 16×2 + 底面 2 + 低端板厚竖面 2 + 高端后端竖面 2 = 70
    assert res["quads"] == 70, "四边形面应为 70，实为 %d" % res["quads"]
    s = res["surfaces"]
    assert all(len(q) == 4 for sf in s for q in sf["quads"]), "每个面应为 4 点"
    # 所有几何必须落在各自矩形范围内（米）
    rects = [(0.731, 3.131, 1.212, 3.312), (-0.1429, 3.9673, -3.2517, -1.1826)]
    for sf in s:
        pts = [p for q in sf["quads"] for p in q]
        ok = False
        for rx0, rx1, ry0, ry1 in rects:
            if all(rx0 - 1e-6 <= x <= rx1 + 1e-6 and ry0 - 1e-6 <= y <= ry1 + 1e-6
                   for x, y, z in pts):
                ok = True
                break
        assert ok, "几何超出所有梯段矩形：%s" % sf["name"]
    # 前 n-1 级 150mm、末级吸收高差超出/不足：上方段(7级)末级踏面300mm/踢面3100mm，
    # 下方段(9级)末级踏面1710mm/踢面100mm；两段实际总高都严格等于标注高差
    def last_tread_mm(seg_index):
        faces = [sf for sf in s if sf["segment"] == seg_index and "踏面" in sf["note"]]
        return float(re.search(r"踏面(\d+)", faces[-1]["note"]).group(1))
    def last_riser_mm(seg_index):
        faces = [sf for sf in s if sf["segment"] == seg_index and "踢面" in sf["note"]]
        return float(re.search(r"踢面(\d+)", faces[-1]["note"]).group(1))
    assert abs(last_tread_mm(1) - 300) <= 1, "上方段(7级)末级踏面应约300mm"
    assert abs(last_tread_mm(2) - 1710) <= 2, "下方段(9级)末级踏面应约1710mm"
    assert abs(last_riser_mm(1) - 3100) <= 2, "上方段(7级)末级踢面应吸收不足=3100mm"
    assert abs(last_riser_mm(2) - 100) <= 2, "下方段(9级)末级踢面应扣掉超出=100mm"
    assert abs(g1["riser_last_mm"] - 3100) <= 2 and abs(g2["riser_last_mm"] - 100) <= 2, \
        "段摘要应透出末级踢面高度"
    assert abs(g1["z_top"] - 4.0) < 1e-6 and abs(g1["elev_gap_m"]) < 1e-6, \
        "上方段实际总高应严格等于标注高差 4.0m"
    assert abs(g2["z_top"] - 1.3) < 1e-6 and abs(g2["elev_gap_m"]) < 1e-6, \
        "下方段实际总高应严格等于标注高差 1.3m"
    # 2026-12-23 闭合壳体自检：每段两侧阶梯封板(2n) + 底面 + 前后端竖面(2) = 2n+3，
    # 底面下沉 SLAB_THICK_M=150mm，侧面封板与端头竖面均封到底面
    for g in (g1, g2):
        cl = [sf for sf in s if sf["segment"] == g["index"] and "侧面封板" in sf["name"]]
        assert len(cl) == 1, "梯段%d 应恰好有 1 组侧面封板" % g["index"]
        qs = cl[0]["quads"]
        assert len(qs) == 2 * g["steps"] + 3, \
            "梯段%d 封板面数应为 2n+3，实为 %d" % (g["index"], len(qs))
        zmin = min(p[2] for q in qs for p in q)
        assert abs(zmin - (g["z_low"] - SLAB_THICK_M)) < 1e-6, \
            "梯段%d 封板底面应为 z_low-150mm，实为 %.4f" % (g["index"], zmin)
        bottom = [q for q in qs if all(abs(p[2] - zmin) < 1e-6 for p in q)]
        assert len(bottom) == 1, "梯段%d 应有 1 个水平底面" % g["index"]
    print("stair 自检通过（2 段 / 16 级 / 70 四边形面 / 走向看横截线 / 高差+平面双规则 / 末级踢面吸收超出与不足 / 侧面封板封到下沉150mm底面 / 几何在矩形内）")

    # 单标高场景：矩形 1623.2(x) × 2069.1(y)，长边是 y；横截线是竖线 → 走向 x
    # 高端标高 1.300 放在 2m 关联范围外(13200>12732.7)，被忽略 → 只关联 1 个标高
    # （2026-12-23 扩大关联范围后，原 11223 距端仅 490mm 会被关联，故移远保持单标高场景）
    doc2 = ezdxf.new("R2010")
    msp2 = doc2.modelspace()
    doc2.layers.add(L)
    doc2.layers.add(E)
    p3 = [(9109.5, -1182.6), (10732.7, -1182.6),
          (10732.7, -3251.7), (9109.5, -3251.7)]
    for a, b in zip(p3, p3[1:] + p3[:1]):
        msp2.add_line(a, b, dxfattribs={"layer": L})
    msp2.add_line((9109.5, -1182.6), (9109.5, -3251.7), dxfattribs={"layer": E})
    msp2.add_line((10732.7, -1182.6), (10732.7, -3251.7), dxfattribs={"layer": E})
    for txt, pos in [("%%P0.000", (9300.0, -1818.0)), ("1.300", (13200.0, -1818.0))]:
        t = msp2.add_text(txt, dxfattribs={"layer": E})
        t.dxf.insert = (pos[0], pos[1], 0)
    tmp2 = os.path.join(tempfile.gettempdir(), "stair_selftest_single.dxf")
    doc2.saveas(tmp2)
    r2 = compute_stair_geometry(tmp2)
    os.remove(tmp2)
    assert not r2["ok"], "单端标高应跳过并报错，不应返回 ok"
    assert r2["segments"] == [] and r2["surfaces"] == [], "单端标高段不应生成几何"
    assert "两端标高" in r2["error"], "报错应说明缺少两端标高：" + r2["error"]
    # 级数规则边界：高差 ≤ 0 跳过；高差进位与平面受限两分支
    assert _decide_steps(4.0, 1.3, 1.3, _no_log, 1) is None, "等高差应跳过"
    assert _decide_steps(4.0, 1.3, 0.0, _no_log, 1) is None, "负高差应跳过"
    assert _decide_steps(4.0, 0.0, 1.3, _no_log, 1) == 9, "高差1.3m应进位9级"
    assert _decide_steps(2.1, 0.0, 4.0, _no_log, 1) == 7, "平面受限应7级"
    print("stair 单标高自检通过（跳过并报错 / 高差≤0跳过 / 高差进位与平面受限两分支）")

    # 斜梯段场景：旋转约30°的矩形，两条斜横截线（段头/段尾线）。
    # 验证：斜梯段能建出、axis=diag、步数按边线实际长度÷300、几何落在斜框内。
    doc3 = ezdxf.new("R2010")
    msp3 = doc3.modelspace()
    doc3.layers.add(L)
    doc3.layers.add(E)
    slant = [(8737.1, 5965.7), (10812.0, 4759.5), (8749.7, 1212.0), (6674.8, 2418.2)]
    msp3.add_lwpolyline(slant, close=True, dxfattribs={"layer": L})
    # 两条斜横截线 = 斜矩形的两条对边（标高图层）
    msp3.add_line((8737.1, 5965.7), (10812.0, 4759.5), dxfattribs={"layer": E})
    msp3.add_line((6674.8, 2418.2), (8749.7, 1212.0), dxfattribs={"layer": E})
    for txt, pos in [("-2", (9680.0, 5472.0)), ("1", (7647.0, 1800.0))]:
        t = msp3.add_text(txt, dxfattribs={"layer": E})
        t.dxf.insert = (pos[0], pos[1], 0)
    tmp3 = os.path.join(tempfile.gettempdir(), "stair_selftest_diag.dxf")
    doc3.saveas(tmp3)
    r3 = compute_stair_geometry(tmp3)
    os.remove(tmp3)
    assert r3["ok"], "斜梯段几何计算失败：" + r3["error"]
    assert len(r3["segments"]) == 1, "斜梯段场景应生成 1 段，实为 %d" % len(r3["segments"])
    g4 = r3["segments"][0]
    assert g4["axis"] == "diag", "斜梯段 axis 应为 diag，实为 %s" % g4["axis"]
    assert abs(g4["plan_m"] - 4.103) < 0.01, "斜梯段边线应约 4.103m，实为 %.3f" % g4["plan_m"]
    assert g4["steps"] == 13, "边线 4.103m÷300 应 13 级，实为 %d" % g4["steps"]
    assert abs(g4["z_low"] - (-2.0)) < 1e-9, "斜梯段低端应为 -2.000，实为 %s" % g4["z_low"]
    assert abs(g4["z_top"] - 1.0) < 1e-6 and abs(g4["elev_gap_m"]) < 1e-6, \
        "斜梯段实际总高应严格等于标注高差 3.0m（低端-2→高端1），实为 %s" % g4["z_top"]
    assert abs(g4["riser_last_mm"] - 1200) <= 2, \
        "斜梯段末级踢面应吸收不足=1200mm，实为 %s" % g4["riser_last_mm"]
    # 几何落在斜矩形内：用局部坐标投影判定（不依赖多边形顶点顺序/射线法边界问题）
    # 斜框局部坐标：原点=A(低端横截线端点)，v 沿横截线(A→B)，u 垂直 v(低→高)
    A = (slant[0][0] * 0.001, slant[0][1] * 0.001)
    B = (slant[1][0] * 0.001, slant[1][1] * 0.001)
    D = (slant[3][0] * 0.001, slant[3][1] * 0.001)
    W = math.hypot(B[0] - A[0], B[1] - A[1])       # 宽度 = |AB|
    vv = ((B[0] - A[0]) / W, (B[1] - A[1]) / W)
    uu = (-vv[1], vv[0])
    if uu[0] * (D[0] - A[0]) + uu[1] * (D[1] - A[1]) < 0:
        uu = (-uu[0], -uu[1])
    span_chk = abs(uu[0] * (D[0] - A[0]) + uu[1] * (D[1] - A[1]))
    def in_slant(pt):
        px, py = pt[0] - A[0], pt[1] - A[1]
        w = px * vv[0] + py * vv[1]
        s = px * uu[0] + py * uu[1]
        tol = 1e-4
        return -tol <= w <= W + tol and -tol <= s <= span_chk + tol
    pts4 = [p for sf in r3["surfaces"] for q in sf["quads"] for p in q]
    outside = [p for p in pts4 if not in_slant(p)]
    assert not outside, "斜梯段有 %d 个点跑出斜矩形框外，样例=%s" % (len(outside), outside[:2])
    print("stair 斜梯段自检通过（1 段 / 13 级 / axis=diag / 边线4.103m / 几何在斜框内）")

    # ---- 2026-12-23 新规则自检 ----
    # (a) 横截线两端搭边：矩形 2400×2100，段头/段尾是上下两条横线；底边下方
    #     再接两条贴左右边线的竖线（另一端在矩形外 2.5m，只碰到底边一条边），
    #     这两条相邻对象线不能参与定轴，走向仍应定为 y（旧逻辑会 vert+horiz
    #     同时非零 → 定不了轴跳过）。
    # (b) 扩大标高文字关联范围：-0.45 在矩形左侧 800mm 外（旧 20%=240mm
    #     关联不到），新口径（宽度带±300 + 距端≤2m）应能关联并建出 3 级。
    # (c) 两端不共用同一文字：两个文字都偏在左端，若两端各取最近会取到同一
    #     个文字导致高差 0 跳过；新逻辑在“不同文字对”里选最优，建出 2 级。
    doc4 = ezdxf.new("R2010")
    m4 = doc4.modelspace()
    doc4.layers.add(L)
    doc4.layers.add(E)
    q1 = [(0.0, 0.0), (2400.0, 0.0), (2400.0, 2100.0), (0.0, 2100.0)]
    m4.add_lwpolyline(q1, close=True, dxfattribs={"layer": L})
    m4.add_line((0.0, 0.0), (2400.0, 0.0), dxfattribs={"layer": E})
    m4.add_line((0.0, 2100.0), (2400.0, 2100.0), dxfattribs={"layer": E})
    m4.add_line((0.0, 0.0), (0.0, -2500.0), dxfattribs={"layer": E})
    m4.add_line((2400.0, 0.0), (2400.0, -2500.0), dxfattribs={"layer": E})
    for txt, pos in [("-1.2", (1200.0, 200.0)), ("0", (1200.0, 1900.0))]:
        t = m4.add_text(txt, dxfattribs={"layer": E})
        t.dxf.insert = (pos[0], pos[1], 0)

    q2 = [(5000.0, 0.0), (6200.0, 0.0), (6200.0, 2400.0), (5000.0, 2400.0)]
    m4.add_lwpolyline(q2, close=True, dxfattribs={"layer": L})
    m4.add_line((5000.0, 0.0), (5000.0, 2400.0), dxfattribs={"layer": E})
    m4.add_line((6200.0, 0.0), (6200.0, 2400.0), dxfattribs={"layer": E})
    for txt, pos in [("-0.45", (4200.0, 1200.0)), ("0", (6150.0, 1200.0))]:
        t = m4.add_text(txt, dxfattribs={"layer": E})
        t.dxf.insert = (pos[0], pos[1], 0)

    q3 = [(8000.0, 0.0), (8600.0, 0.0), (8600.0, 600.0), (8000.0, 600.0)]
    m4.add_lwpolyline(q3, close=True, dxfattribs={"layer": L})
    m4.add_line((8000.0, 0.0), (8000.0, 600.0), dxfattribs={"layer": E})
    m4.add_line((8600.0, 0.0), (8600.0, 600.0), dxfattribs={"layer": E})
    for txt, pos in [("0", (8020.0, 300.0)), ("-0.6", (8060.0, 500.0))]:
        t = m4.add_text(txt, dxfattribs={"layer": E})
        t.dxf.insert = (pos[0], pos[1], 0)

    tmp4 = os.path.join(tempfile.gettempdir(), "stair_selftest_newrules.dxf")
    doc4.saveas(tmp4)
    r4 = compute_stair_geometry(tmp4)
    os.remove(tmp4)
    assert r4["ok"], "新规则场景应成功：%s（跳过：%s）" % (r4["error"], r4["skipped"])
    assert len(r4["segments"]) == 3, \
        "应有 3 段，实为 %d（跳过：%s）" % (len(r4["segments"]), r4["skipped"])
    ga = next(g for g in r4["segments"]
              if abs(g["z_low"] + 1.2) < 1e-9 and abs(g["plan_m"] - 2.1) < 1e-6)
    assert ga["axis"] == "y", "相邻竖线不应干扰定轴，走向应 y，实为 %s" % ga["axis"]
    assert ga["steps"] == 7, "高差1.2m 平面2.1m 应 7 级，实为 %d" % ga["steps"]
    gb = next(g for g in r4["segments"] if abs(g["z_low"] + 0.45) < 1e-9)
    assert abs(gb["plan_m"] - 1.2) < 1e-6 and gb["axis"] == "x" and gb["steps"] == 3, \
        "左外 800mm 的文字应能关联并建 3 级：%r" % (gb,)
    gc = next(g for g in r4["segments"] if abs(g["z_low"] + 0.6) < 1e-9)
    assert abs(gc["plan_m"] - 0.6) < 1e-6 and gc["axis"] == "x" and gc["steps"] == 2, \
        "两端应取不同文字（0 与 -0.6）建 2 级：%r" % (gc,)
    print("stair 新规则自检通过（横截线两端搭边 / 文字关联范围扩大 / 两端不共用文字）")


if __name__ == "__main__":
    if "--selftest" in sys.argv or len(sys.argv) == 1:
        _self_test()
    else:
        res = compute_stair_geometry(sys.argv[1])
        print("ok=%s segments=%s steps=%s quads=%s error=%s"
              % (res["ok"], len(res["segments"]), res["steps"], res["quads"], res["error"]))
        for g in res["segments"]:
            if g["z_high"] is None:
                print("  梯段%d: %d级 平面%.3fm 末级%.0fmm 低端%.2f→高端未知 实际%.2f %s轴 单标高"
                      % (g["index"], g["steps"], g["plan_m"], g["tread_last_mm"],
                         g["z_low"], g["z_top"], g["axis"]))
            else:
                print("  梯段%d: %d级 平面%.3fm 末级踏面%.0fmm 末级踢面%.0fmm 标高%.2f→%.2f 实际%.2f 偏差%+.2fm"
                      % (g["index"], g["steps"], g["plan_m"], g["tread_last_mm"],
                         g.get("riser_last_mm", 150), g["z_low"], g["z_high"],
                         g["z_top"], g["elev_gap_m"]))
