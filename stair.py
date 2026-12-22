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
     标高文字只判哪端是段头（低）、哪端是段尾（高），不参与定轴。
     绝不按"矩形长边"定轴——那会让横截线水平的梯段方向判反。
  4. 步数 = 平面距离 ÷ 300mm 取整（floor），忽略按高差算出的级数；
     几何只在梯段矩形范围内生成，绝不超出楼梯范围。
  5. 每步固定 150mm 高；平面余量并到最后一级踏面。
  6. 单位约定（与坡度一致）：平面单位由界面选、默认 mm（unit_scale=0.001）；
     标高文字恒按米；z 只取标高米值，不乘平面单位。
  7. 后果（用户已知悉并接受）：固定 150mm + 平面定步数，终点标高与标注可能不符，
     结果里如实给出 elev_gap_m，便于反推。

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


def _no_log(msg):
    pass


def _face(a, b, c, d):
    """矩形四点 → 一个四边形面（点列表）。"""
    return [a, b, c, d]


def _parse_elev(text):
    """从标高文字取米值：'%%P0.000'→0.0，'1.300'→1.3，'4'→4.0。"""
    t = re.sub(r"%%.", "", text or "")
    m = re.search(r"[-+]?\d+(?:\.\d+)?", t)
    return float(m.group()) if m else None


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
    返回 ("x"|"y", 匹配的横截线条数)。找不到共线横截线时返回 (None, 0)，
    调用方需据实报错，绝不改用"矩形长边"猜测（那是被明确否决的做法）。
    """
    x0, x1, y0, y1 = rect
    vert = horiz = 0
    for a, b in crosses:
        dx, dy = abs(b[0] - a[0]), abs(b[1] - a[1])
        if max(dx, dy) < tol:          # 太短，非横截线
            continue
        if dx <= tol and min(a[1], b[1]) <= y1 + tol and max(a[1], b[1]) >= y0 - tol:
            # 竖线：x 落在矩形左右边界附近，且纵向覆盖矩形
            if abs(a[0] - x0) <= tol or abs(a[0] - x1) <= tol:
                vert += 1
        elif dy <= tol and min(a[0], b[0]) <= x1 + tol and max(a[0], b[0]) >= x0 - tol:
            # 横线：y 落在矩形上下边界附近，且横向覆盖矩形
            if abs(a[1] - y0) <= tol or abs(a[1] - y1) <= tol:
                horiz += 1
    if vert and not horiz:
        return "x", vert            # 横截线竖直 → 边线(走向)沿 x
    if horiz and not vert:
        return "y", horiz           # 横截线水平 → 边线(走向)沿 y
    return None, max(vert, horiz)


def _elev_texts(msp, layer_names):
    """取标高文字：优先标高图层；没有则取所有形似标高的 TEXT。"""
    out = []
    for e in msp.query("TEXT"):
        if e.dxf.layer in layer_names:
            v = _parse_elev(e.dxf.text)
            if v is not None:
                out.append((e.dxf.insert.x, e.dxf.insert.y, v))
    return out


def _rect_elevs(rect, elevs):
    """取与该梯段关联的标高文字：落在矩形包围盒外扩 20% 范围内。"""
    x0, x1, y0, y1 = rect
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
         "quads": 0, "steps": 0, "error": ""}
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
                say("梯段%d 标高图层找不到段头/段尾横截线，无法定边线方向，跳过（不用长边猜）" % si)
                continue
            es = _rect_elevs(rect, elevs)
            if not es:
                say("梯段%d 无关联标高文字，跳过" % si)
                continue
            single_elev = len(es) < 2
            if single_elev:
                say("梯段%d 仅关联 1 个标高，按单端标高生成（超出范围的标高忽略）" % si)

            # 走向轴已由横截线（段头/段尾线）定为 axis；边线垂直于横截线。
            # 段头/段尾在边线上的两个端点：
            ends = [x0, x1] if axis == "x" else [y0, y1]
            coord = (lambda e: e[0]) if axis == "x" else (lambda e: e[1])
            w0, w1 = ((y0 * unit_scale, y1 * unit_scale) if axis == "x"
                      else (x0 * unit_scale, x1 * unit_scale))

            if single_elev:
                # 单标高：文字只判哪一端是段头（低端），走向仍沿边线
                e = es[0]
                low_end = ends[0] if abs(coord(e) - ends[0]) <= abs(coord(e) - ends[1]) else ends[1]
                z_low, z_high = e[2], None
            else:
                # 两端标高：取距该端最近的标高文字，低端=段头、高端=段尾
                zs = [min(es, key=lambda e: abs(coord(e) - end))[2] for end in ends]
                z_low, z_high = min(zs), max(zs)
                low_end = ends[0] if zs[0] == z_low else ends[1]
            # 从段头（低）向段尾（高）铺：低端在 ends[0] 时方向为 +1
            direction = 1 if ends[0] == low_end else -1

            # 步数按平面距离（用户最终规则），不再按高差
            span_m = (ends[1] - ends[0]) * unit_scale
            n = max(1, int(math.floor(span_m / 0.300 + 1e-9)))
            tread_last = span_m - 0.300 * (n - 1)
            if tread_last <= 0:
                tread_last = span_m / n   # 兜底（理论上不该发生）

            r0 = low_end * unit_scale
            s = 0.0                 # 已走平面距离（米）
            z = z_low
            for i in range(n):
                tre = 0.300 if i < n - 1 else tread_last
                ris = 0.150         # 固定步高（用户定）
                u0 = r0 + direction * s
                u1 = r0 + direction * (s + tre)
                z2 = z + ris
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
                say("梯段%d 踏步%02d 踏面%.0f 踢面%.0f z=%.3f→%.3f"
                    % (si, i + 1, tre * 1000, ris * 1000, z, z2))
                s += tre
                z = z2

            elev_gap = (z - z_high) if z_high is not None else None
            seg = {
                "index": si, "steps": n, "plan_m": round(span_m, 4),
                "tread_last_mm": round(tread_last * 1000, 1),
                "z_low": z_low, "z_high": z_high,
                "z_top": round(z, 4),
                "elev_gap_m": round(elev_gap, 4) if elev_gap is not None else None,
                "axis": axis, "single_elev": single_elev,
                "cross_lines": n_cross,   # 定轴依据：匹配的段头/段尾横截线条数
            }
            r["segments"].append(seg)
            gap_note = ("标注总高 %.3fm（偏差 %+.3fm）" % (z_high, elev_gap)) \
                if z_high is not None else "高端标高未知（单端，超出范围忽略）"
            say("梯段%d：%d 级，平面 %.3fm，末级踏面 %.0fmm，"
                "低端 %.3fm，实际总高 %.3fm，%s"
                % (si, n, span_m, tread_last * 1000, z_low, z - z_low, gap_note))

        if not r["surfaces"]:
            r["error"] = "未生成任何梯段几何（标高文字不足）"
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
    assert g1["steps"] == 7, "上方段走向y、跨度2.1m应7级，实为 %d" % g1["steps"]
    assert g2["steps"] == 13, "下方段走向x、跨度4.11m应13级，实为 %d" % g2["steps"]
    assert res["steps"] == 20, "总步数应为 20，实为 %d" % res["steps"]
    assert res["quads"] == 40, "四边形面应为 40，实为 %d" % res["quads"]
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
    # 固定步高 + 末级余量：上方段(7级)末级300mm，下方段(13级)末级510mm
    def last_tread_mm(seg_index):
        faces = [sf for sf in s if sf["segment"] == seg_index]
        return float(re.search(r"踏面(\d+)", faces[-1]["note"]).group(1))
    assert abs(last_tread_mm(1) - 300) <= 1, "上方段(7级)末级踏面应约300mm"
    assert abs(last_tread_mm(2) - 510) <= 2, "下方段(13级)末级踏面应约510mm"
    assert abs(g1["z_top"] - 1.05) < 1e-6 and abs(g1["elev_gap_m"] + 2.95) < 1e-6, \
        "上方段实际总高应 1.05m、偏差 -2.95m"
    assert abs(g2["z_top"] - 1.95) < 1e-6 and abs(g2["elev_gap_m"] - 0.65) < 1e-6, \
        "下方段实际总高应 1.95m、偏差 +0.65m"
    print("stair 自检通过（2 段 / 20 级 / 40 四边形面 / 走向看横截线不看长边 / 固定150mm / 几何在矩形内）")

    # 单标高场景：矩形 1623.2(x) × 2069.1(y)，长边是 y；横截线是竖线 → 走向 x
    # 高端标高 1.300 在矩形外(11223>11057)，被忽略 → 只关联 1 个标高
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
    for txt, pos in [("%%P0.000", (9300.0, -1818.0)), ("1.300", (11223.0, -1818.0))]:
        t = msp2.add_text(txt, dxfattribs={"layer": E})
        t.dxf.insert = (pos[0], pos[1], 0)
    tmp2 = os.path.join(tempfile.gettempdir(), "stair_selftest_single.dxf")
    doc2.saveas(tmp2)
    r2 = compute_stair_geometry(tmp2)
    os.remove(tmp2)
    assert r2["ok"], "单标高几何计算失败：" + r2["error"]
    assert len(r2["segments"]) == 1, "单标高场景应生成 1 段"
    g3 = r2["segments"][0]
    assert g3["single_elev"] is True, "应标记为单标高段"
    assert g3["z_high"] is None and g3["elev_gap_m"] is None, "单标高段高端应为未知"
    assert abs(g3["z_low"] - 0.0) < 1e-9, "低端标高应为 0.000"
    # 长边是 y，但横截线竖直 → 走向沿 x（再次验证不看长边）
    assert g3["axis"] == "x", "单标高段横截线竖直，走向应沿 x（非长边y），实为 %s" % g3["axis"]
    assert g3["steps"] == 5, "走向x、跨度1.623m应5级，实为 %d" % g3["steps"]
    # 几何落在矩形内
    pts3 = [p for sf in r2["surfaces"] for q in sf["quads"] for p in q]
    assert all(9.1095 - 1e-6 <= x <= 10.7327 + 1e-6 and -3.2517 - 1e-6 <= y <= -1.1826 + 1e-6
               for x, y, z in pts3), "单标高段几何应落在矩形内"
    print("stair 单标高自检通过（1 段 / 5 级 / 走向看横截线x / 低端0.000 / 高端未知 / 几何在矩形内）")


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
                print("  梯段%d: %d级 平面%.3fm 末级%.0fmm 标高%.2f→%.2f 实际%.2f 偏差%+.2fm"
                      % (g["index"], g["steps"], g["plan_m"], g["tread_last_mm"],
                         g["z_low"], g["z_high"], g["z_top"], g["elev_gap_m"]))
