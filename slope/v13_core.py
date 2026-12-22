# -*- coding: utf-8 -*-
"""v13 规则核心计算（参数化）：
1) 分大段按标高线，相邻标高线之间为大段，同标高段不跳过；
2) 由坡度标示（百分比文字+箭头）确定的坡面不分段，按坡度建面；
3) 大段内分小段：长边每 step_mm 切分，最少 min_seg 段（默认10，可调），
   短边与长边同段数均分，两条边线同向（段头->段尾）内插标高后连相同标高点。
分大段与边线配对骨架复用 all_faces_v10.py，核心程序 slope2su.py 不动。
"""
import os, sys, math, re
ROOT = os.path.dirname(os.path.abspath(__file__))
WORK = ROOT
DXF_DEFAULT = None
sys.path.insert(0, ROOT)


def compute(min_seg=10, step_mm=100.0, dxf_path=None, use_raw_anchor=True):
    """返回 dict：RINGS, SEG_DATA, CONTS, GRADE_FACES, PARAMS, results"""
    if not dxf_path:
        raise ValueError("必须提供 dxf_path（DXF 文件路径）")
    dxf_path = os.path.abspath(dxf_path)
    if not os.path.exists(dxf_path):
        raise FileNotFoundError("DXF 不存在：" + dxf_path)
    import ezdxf
    from shapely.geometry import Point, Polygon

    src = open(WORK + "/all_faces_v10.py", encoding="utf-8").read()
    # 替换 DXF 路径（支持外部传入）——源文件里是 DXF = ROOT + ...
    head = src.rsplit("import matplotlib.pyplot as plt", 1)[0]
    root_fwd = ROOT.replace("\\", "/")
    dxf_fwd = dxf_path.replace("\\", "/")
    head = re.sub(r'^ROOT\s*=.*$', 'ROOT = %r' % root_fwd, head, count=1, flags=re.M)
    head = re.sub(r'^DXF\s*=.*$', 'DXF = %r' % dxf_fwd, head, count=1, flags=re.M)

    # 1) 同标高段不跳过
    old1 = '        za, zb = anchors[ai]["z"], anchors[aj]["z"]\n        if abs(za - zb) < 1e-9:\n            continue'
    new1 = '        za, zb = anchors[ai]["z"], anchors[aj]["z"]\n        same_z = abs(za - zb) < 1e-9'
    assert old1 in head, "old1 missing"
    head = head.replace(old1, new1, 1)

    # 2) 分小段段数：长边每 step_mm 切分，最小 min_seg 段；短边同段数
    old2 = '''        kinds = set()
        for (sa, sb, dr, zs, ze, mode) in specs:
            kinds |= kinds_dir(sa, sb, dr) if mode == "comp" else kinds_between(sa, sb)
        # 用户规则：两条边线中任一为混合线(弧+直线)，两侧同分30段
        if "arc" in kinds and "line" in kinds:
            nseg = 30
        elif "arc" in kinds:
            nseg = 10
        else:
            nseg = 1'''
    new2 = '''        lens = [((sb - sa) * dr) % L for (sa, sb, dr, zs, ze, mode) in specs]
        nseg = max(int(MIN_SEG), int(math.ceil(max(lens) / (STEP_MM / 1000.0))))'''
    assert old2 in head, "old2 missing"
    head = head.replace(old2, new2, 1)

    # 3) 记录等高线与大段结构
    old3 = '''        if len(samples) == 2:
            for pa, pb in zip(samples[0], samples[1]):
                if math.dist(pa[:2], pb[:2]) > 1e-6:
                    segs.append((pa[:2], pb[:2], pa[2]))
                    CONTS.setdefault(fi,[]).append((pa[:2],pb[:2],pa[2]))'''
    new3 = '''        if len(samples) == 2:
            for pa, pb in zip(samples[0], samples[1]):
                if math.dist(pa[:2], pb[:2]) > 1e-6:
                    segs.append((pa[:2], pb[:2], pa[2]))
                    CONTS.setdefault(fi,[]).append((pa[:2],pb[:2],pa[2]))
            SEG_DATA.setdefault(fi,[]).append({"ai":ai,"aj":aj,"za":za,"zb":zb,
                "same_z":same_z,"nseg":nseg,"lens":lens,
                "samples":[list(s) for s in samples]})'''
    assert old3 in head, "old3 missing"
    head = head.replace(old3, new3, 1)

    # 4) 分大段边界：端点落在面边界上用 CAD 原始端点；端点偏离边界则沿标高线延长到边界
    if use_raw_anchor:
        old4 = "        p1, p2 = extend_to_boundary(ring, a, b)"
        new4 = ("        _pa = ringline.interpolate(ringline.project(Point(a)))\n"
                "        _pb = ringline.interpolate(ringline.project(Point(b)))\n"
                "        p1, p2 = (_pa.x, _pa.y), (_pb.x, _pb.y)\n"
                "        if ringline.distance(Point(a)) > 0.2 or ringline.distance(Point(b)) > 0.2:\n"
                "            p1, p2 = extend_to_boundary(ring, a, b)")
        assert old4 in head, "old4 missing"
        head = head.replace(old4, new4, 1)

    head = ("SEG_DATA = {}\nMIN_SEG = %d\nSTEP_MM = %.3f\n" % (int(min_seg), float(step_mm))) + head
    ns = {}
    exec(compile(head, "v13calc", "exec"), ns)
    RINGS, SEG_DATA, CONTS = ns["RINGS"], ns["SEG_DATA"], ns["CONTS"]

    # 4) 识别「由坡度标示的坡」：面内有坡度百分比文字，且全部标高线同标高
    import slope2su as S
    doc = ezdxf.readfile(dxf_path)
    grades = S.parse_texts(doc)[1]
    arrows = S.parse_arrows(doc)
    grade_faces = {}
    for fi in range(len(RINGS)):
        ring, anchors = RINGS[fi]
        poly = Polygon(ring).buffer(0)
        zs = [a["z"] for a in anchors]
        if not zs or (max(zs) - min(zs) >= 1e-9):
            continue
        inside = [g for g in grades if poly.contains(Point(g["x"] / 1000.0, g["y"] / 1000.0))]
        if inside:
            g = inside[0]
            ar = [a for a in arrows if poly.contains(Point(a["apex"][0] / 1000.0, a["apex"][1] / 1000.0))]
            grade_faces[fi] = {"g": g["g"], "text": g["text"], "z": zs[0],
                               "arrow": ar[0] if ar else None}
    # 坡度标示面不分段
    for fi in grade_faces:
        CONTS.pop(fi, None)
        SEG_DATA.pop(fi, None)

    return {
        "RINGS": RINGS, "SEG_DATA": SEG_DATA, "CONTS": CONTS,
        "GRADE_FACES": grade_faces, "grades": grades, "arrows": arrows,
        "PARAMS": {"min_seg": int(min_seg), "step_mm": float(step_mm), "dxf": dxf_path},
        "results": ns["results"],
    }
