# -*- coding: utf-8 -*-
"""v13 建模（三角面版）：
- 分大段按标高线(同标高段不跳过)；坡度标示面不分段，按坡度+箭头建单一坡面；
- 长边每100mm切分、最少 min_seg 段(默认10，可调)、短边同段数；
- 按大段分组三角化(段内成带、段间不跨连)，避免跨凹角大三角；
- 同标高段用两侧边线围成水平面，全面同标高按整面边界成面。
核心程序 slope2su.py 不动。
"""
import os, sys, math, json, time, tempfile, subprocess, glob, re
ROOT = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, ROOT)
import slope2su as S
from v13_core import compute

# ---- SU 调用层适配（唯一相对 skill 原版的改动）----------------------------
# skill 原版用 S.find_sketchup()（写死 2021）且启动参数不带种子 .skp；
# 实测 SketchUp 2024 的 -RubyStartup 必须同时带一个 .skp 文件参数才会执行脚本。
# 这里照搬桌面程序 src/skp_cli.py 已验证的做法：优先 2024，2024 带种子文件。
# 坡度分段/三角化算法（slope2su.py / v13_core.py / all_faces_v10.py）一律不动。
SEED_SKP = os.path.join(ROOT, "seed_empty.skp")
_SU_GOOD_YEARS = (2024, 2023, 2022, 2021, 2020)
_SU_SEARCH = [
    r"C:\Program Files\SketchUp\SketchUp *\SketchUp.exe",
    r"C:\Program Files (x86)\SketchUp\SketchUp *\SketchUp.exe",
    r"D:\Program Files\SketchUp\SketchUp *\SketchUp.exe",
    r"D:\SketchUp\SketchUp *\SketchUp.exe",
]


def _su_year(path):
    m = re.search(r"SketchUp\s*(20\d\d)", path, re.I)
    return int(m.group(1)) if m else 0


def find_sketchup_prefer_2024():
    """返回 (exe, year)，优先高版本（2024）；找不到退回 skill 原版查找。"""
    found = {}
    for pat in _SU_SEARCH:
        for p in glob.glob(pat):
            if os.path.isfile(p):
                found[os.path.normcase(p)] = (p, _su_year(p))
    items = sorted(found.values(), key=lambda t: (0 if t[1] in _SU_GOOD_YEARS else 1, -t[1]))
    for p, y in items:
        if y in _SU_GOOD_YEARS:
            return p, y
    if items:
        return items[0]
    legacy = S.find_sketchup()
    return (legacy, _su_year(legacy) if legacy else 0)

LIGHT_RUBY = r"""# encoding: UTF-8
require 'json'
DO_SMOOTH = %s
begin
  data = JSON.parse(File.read("%s"))
  path = "%s"
  status = "%s"
  mdl = Sketchup.active_model
  mdl.entities.clear! if mdl.entities.size > 0
  begin
    opts = mdl.options['UnitsOptions']
    opts['LengthUnit'] = 4 if opts
  rescue
  end
  soft_count = 0
  data.each do |s|
    tris = s['triangles']
    next if !tris || tris.empty?
    grp = mdl.entities.add_group
    grp.name = s['name']
    mat = mdl.materials['S_SLOPE'] || mdl.materials.add('S_SLOPE')
    mat.color = Sketchup::Color.new(200, 120, 70)
    tris.each do |tri|
      begin
        p3 = tri.map { |q| Geom::Point3d.new(q[0], q[1], q[2]) }
        f = grp.entities.add_face(p3[0], p3[1], p3[2])
        if f
          f.material = mat
          f.back_material = mat
        end
      rescue
      end
    end
    # 消隐内部三角网格边线：只柔化被两个面共享的边，保留外轮廓硬线
    if DO_SMOOTH
      begin
        cnt = {}
        grp.entities.each do |face|
          next unless face.is_a?(Sketchup::Face)
          face.edges.each do |e|
            cnt[e.entityID] ||= [e, 0]
            cnt[e.entityID][1] += 1
          end
        end
        cnt.each_value do |e, n|
          next if n < 2
          e.soft = true
          e.smooth = true
          soft_count += 1
        end
      rescue
      end
    end
  end
  mdl.save(path)
  File.write(status, 'OK|soft=' + soft_count.to_s)
rescue Exception => e
  File.write("%s", 'ERR: ' + e.message)
end
"""


def make_skp_light(surfaces, out_dir, smooth_edges=True):
    exe, year = find_sketchup_prefer_2024()
    if not exe:
        raise RuntimeError("未找到 SketchUp.exe")
    tmp = tempfile.mkdtemp(prefix="slope2su_light_")
    json_path = os.path.join(tmp, "model.json")
    rb_path = os.path.join(tmp, "build.rb")
    status_path = os.path.join(tmp, "status.txt")
    err_path = os.path.join(tmp, "error.txt")
    final_skp = os.path.join(out_dir, "坡度模型.skp")
    skp_path = os.path.join(tmp, "坡度模型.skp")
    with open(json_path, "w", encoding="utf-8") as f:
        json.dump(surfaces, f, ensure_ascii=False)
    with open(rb_path, "w", encoding="utf-8") as f:
        f.write(LIGHT_RUBY % ("true" if smooth_edges else "false",
                              json_path.replace("\\", "/"), skp_path.replace("\\", "/"),
                              status_path.replace("\\", "/"), err_path.replace("\\", "/")))
    log = os.path.join(out_dir, "sketchup.log")
    args = [exe, "-RubyStartup", rb_path]
    # 2024 必须同时带一个 .skp 参数才触发脚本执行（桌面程序已验证）。
    if year and year >= 2024:
        args.append(SEED_SKP if os.path.isfile(SEED_SKP) else skp_path)
    with open(log, "wb") as lf:
        proc = subprocess.Popen(args, stdout=lf, stderr=lf)
        deadline = time.time() + 240
        while time.time() < deadline:
            if os.path.exists(status_path) or os.path.exists(err_path):
                break
            if proc.poll() is not None:
                break
            time.sleep(0.5)
        time.sleep(1)
        subprocess.run(["taskkill", "/F", "/T", "/PID", str(proc.pid)], capture_output=True)
    if os.path.exists(err_path):
        raise RuntimeError("SketchUp 脚本错误：" + open(err_path, encoding="utf-8").read())
    if not os.path.exists(status_path):
        raise RuntimeError("SketchUp 脚本未执行完成")
    if not os.path.exists(skp_path):
        raise RuntimeError("未生成 SKP")
    import shutil as _sh
    last_err = None
    for _ in range(12):
        try:
            _sh.copyfile(skp_path, final_skp)
            return final_skp
        except PermissionError as e:
            last_err = e
            time.sleep(1)
    raise RuntimeError("无法写入 SKP：%s" % last_err)


def seg_triangles(seg):
    ss = seg["samples"]
    if len(ss) != 2:
        return []
    if not seg["same_z"]:
        clines = []
        for pa, pb in zip(ss[0], ss[1]):
            if math.dist(pa[:2], pb[:2]) > 1e-6:
                clines.append([[pa[0], pa[1], pa[2]], [pb[0], pb[1], pb[2]]])
        return S._contours_to_triangles(clines)
    poly3 = ss[0] + list(reversed(ss[1]))
    p2 = [(p[0], p[1]) for p in poly3]
    tris = []
    try:
        for i, j, k in S._triangulate_ring(p2):
            tris.append([list(poly3[i]), list(poly3[j]), list(poly3[k])])
    except Exception:
        pass
    return tris


def grade_surface(fi, ring, gf, grade_texts):
    """坡度标示面：不分段，按坡度百分比 + 箭头方向建单一坡面。"""
    g = gf["g"]
    z0 = gf["z"]
    ar = gf["arrow"]
    if ar:
        dx, dy = ar["dir"]
        n = math.hypot(dx, dy)
        # 坡向由坡度文字“上/下”决定：
        #   “上” → 箭头指向即为上坡方向；“下” → 箭头指向为下坡，取反为上坡。
        txt = gf.get("text", "")
        sign = 1.0 if "上" in txt else (-1.0 if "下" in txt else 1.0)
        ux, uy = (sign * dx / n, sign * dy / n)
    else:
        ux, uy = (0.0, 1.0)
    ref = grade_texts.get(fi, (sum(p[0] for p in ring) / len(ring),
                               sum(p[1] for p in ring) / len(ring)))
    def z_at(p):
        return z0 + g * ((p[0] - ref[0]) * ux + (p[1] - ref[1]) * uy)
    p2 = [(p[0], p[1]) for p in ring]
    tris = []
    for i, j, k in S._triangulate_ring(p2):
        a, b, c = ring[i], ring[j], ring[k]
        tris.append([[a[0], a[1], z_at(a)], [b[0], b[1], z_at(b)], [c[0], c[1], z_at(c)]])
    return tris


def build(min_seg=10, step_mm=100.0, dxf_path=None, out_dir=None, open_su=False, progress=None,
          smooth_edges=True, use_raw_anchor=True):
    def say(msg):
        if progress:
            progress(msg)
        print(msg)
    d = compute(min_seg=min_seg, step_mm=step_mm, dxf_path=dxf_path,
                use_raw_anchor=use_raw_anchor)
    RINGS, SEG_DATA, GRADE_FACES = d["RINGS"], d["SEG_DATA"], d["GRADE_FACES"]
    import ezdxf
    from shapely.geometry import Point, Polygon
    doc = ezdxf.readfile(d["PARAMS"]["dxf"])
    grade_texts = {}
    for e in doc.modelspace():
        if e.dxftype() == "TEXT" and "%%P" in e.dxf.text:
            px, py = e.dxf.insert.x / 1000.0, e.dxf.insert.y / 1000.0
            for fi in GRADE_FACES:
                if Polygon(RINGS[fi][0]).buffer(0).contains(Point(px, py)):
                    grade_texts[fi] = (px, py)

    surfaces = []
    for fi in range(len(RINGS)):
        ring, anchors = RINGS[fi]
        if fi in GRADE_FACES:
            tris = grade_surface(fi, ring, GRADE_FACES[fi], grade_texts)
            note = "坡度标示%s 不分段" % GRADE_FACES[fi]["text"]
        else:
            segs = SEG_DATA.get(fi, [])
            tris = []
            for seg in segs:
                tris.extend(seg_triangles(seg))
            note = "大段%d" % len(segs)
        if not tris:
            continue
        xs = [p[0] for p in ring]; ys = [p[1] for p in ring]
        allz = [p[2] for t in tris for p in t]
        surfaces.append({
            "name": "坡面%02d" % (fi + 1), "shape": "TIN曲面", "ncontours": 0,
            "source_layer": "坡道", "bbox": [min(xs), min(ys), max(xs), max(ys)],
            "z0": round(min(allz), 3), "z1": round(max(allz), 3),
            "kind": "fc-tin", "assumed": False, "serpentine": False, "distorted": False,
            "warnings": ["v13 " + note], "source": ["坡道图层", "标高图层", note],
            "triangles": tris, "boundary": [[x, y, 0.0] for x, y in ring],
            "split_from": False, "coplanar_dev_mm": 0.0,
        })
        say("面%02d %s 三角%d z=%.1f~%.1f" % (fi + 1, note, len(tris), min(allz), max(allz)))
    total = sum(len(s["triangles"]) for s in surfaces)
    say("有效曲面 %d 个，三角面 %d 个" % (len(surfaces), total))
    out = out_dir or os.path.join(ROOT, "out_model")
    os.makedirs(out, exist_ok=True)
    with open(out + "/model.json", "w", encoding="utf-8") as f:
        json.dump({"surfaces": surfaces,
                   "rule": "v13 tri min_seg=%d step_mm=%g" % (min_seg, step_mm)},
                  f, ensure_ascii=False)
    skp = make_skp_light(surfaces, out, smooth_edges=smooth_edges)
    say("SKP: " + skp)
    if open_su:
        exe, _y = find_sketchup_prefer_2024()
        subprocess.Popen([exe, skp])
    return skp, len(surfaces), total


if __name__ == "__main__":
    import argparse
    ap = argparse.ArgumentParser(description="cad2su 坡度建模")
    ap.add_argument("--dxf", required=True, help="输入 DXF 文件路径")
    ap.add_argument("--out", default=None, help="输出目录")
    ap.add_argument("--min-seg", type=int, default=10, help="最少分段数（默认10）")
    ap.add_argument("--step-mm", type=float, default=100.0, help="长边切分步长 mm（默认100）")
    ap.add_argument("--open-su", action="store_true", help="生成后用 SketchUp 打开")
    ap.add_argument("--no-smooth", action="store_true", help="不柔化内部网格边线")
    a = ap.parse_args()
    build(min_seg=a.min_seg, step_mm=a.step_mm, dxf_path=a.dxf, out_dir=a.out,
          open_su=a.open_su, smooth_edges=not a.no_smooth)
