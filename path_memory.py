# -*- coding: utf-8 -*-
"""通用路径记忆模块 v2 —— 任意数量文件、每个文件独立、跨软件不串台。

从 cad2su 实战提炼，并按用户的新要求扩展：
    用户的工作里"多个文件路径"是常态，往往不止三个，以后还会更多；
    每个文件的保存/读取必须是独立通道，彼此绝不串台；
    同一软件重启后要记住，但不同软件之间也不能串台。

两层设计：
    PathSlot    —— 单个文件的独立通道。一个实例只认死 (app, key) 一个槽位，
                   只读写自己那一个文件，物理上不可能碰到别的通道。
    PathMemory  —— 某个软件(app)的路径仓库。仓库里可以开任意多个 key，
                   每个 key 是一个独立 PathSlot；不同 app 落到不同子目录。

存储结构（app 名和 key 都经过清洗，杜绝路径穿越导致的串台）：
    <base_dir>/path_<key>.txt                  # app=None（旧调用方式，兼容原样）
    <base_dir>/<app>/path_<key>.txt            # app 给定（新方式，跨软件隔离）

固化的踩坑修复（都真实发生过，不要删）：
    1. 每个 key 一个独立文件，互不覆盖 —— 解决"选完模型再选 CAD 路径串台"。
    2. app 名做目录隔离 —— 解决"两个软件都叫 cad 这个 key 时互相覆盖"。
    3. key / app 名做字符清洗 —— 防止 '..\\' 之类把路径写到别人的槽位里。
    4. 选"文件夹"记自身；选"文件"记父目录 —— 早期一律 dirname，把输出目录退化成 H:\\。
    5. 过滤程序内部临时目录（默认 out\\_jobs）—— 防止记住任务目录后文件框钻进去。
    6. 读取时校验路径仍存在，失效返回空串，让调用方回退默认目录。
    7. 任意数量 key —— 去掉写死的三类白名单；给了 keys 才限制（兼容旧用法）。

用法（给不写代码的人：这段不用看，直接跟 AI 说要记几个路径即可）：
    # 一个软件一个仓库
    pm = PathMemory(r"H:\\我的项目\\out", app="cad2su")
    pm.remember("cad",   r"H:\\图纸\\总图.dxf")       # 第 1 个文件
    pm.remember("model", r"H:\\模型\\墙.skp")         # 第 2 个文件
    pm.remember("贴图",  r"H:\\贴图")                  # 第 N 个文件，无需预先登记
    d = pm.read("cad")                                # 读回来，重启后依然有效

    # 想拿"某个文件"的独立通道，单独传给别的模块也行：
    slot = pm.slot("cad")
    slot.remember(r"H:\\图纸\\总图.dxf")
    slot.read()

    # 另一个软件即便用同名 key 'cad'，也落在别的目录，绝不串台：
    pm2 = PathMemory(r"H:\\我的项目\\out", app="cad2sculta")
    pm2.remember("cad", r"H:\\别的图纸.dxf")

    # 旧调用方式依然可用（app=None，文件位置和老版本完全一致）：
    old = PathMemory(r"H:\\我的项目\\out")
    old.remember("cad", r"H:\\图纸\\总图.dxf")
"""
import os
import re

# 旧版别名映射：外部把"选文件夹"叫 folder，归一到 outdir（保留兼容）
ALIASES = {"folder": "outdir"}

# 内部临时目录片段：记忆路径含这些片段就被忽略，防止污染下次打开位置
DEFAULT_SKIP_DIRS = ("out\\_jobs", "out/_jobs")

# key / app 名只允许这些字符，其余替换成下划线，杜绝路径穿越
_SAFE_RE = re.compile(r"[^0-9A-Za-z_\u4e00-\u9fff]")


def _safe(name):
    """清洗名字：去掉会跳出目录的字符，保证一个槽位永远只对应一个文件。"""
    name = str(name).strip()
    if not name:
        return "_empty"
    cleaned = _SAFE_RE.sub("_", name)
    return cleaned or "_empty"


def normalize(name):
    """对外暴露的清洗函数，别的模块可复用。"""
    return _safe(name)


class PathSlot:
    """单个文件的独立路径通道。实例只认死一个 (base_dir, app, key) 槽位。"""

    def __init__(self, base_dir, key, app=None, skip_dirs=None, aliases=None):
        self.base_dir = os.path.abspath(base_dir)
        self.key = _safe(key)
        self.app = _safe(app) if app else None
        self.skip_dirs = tuple(skip_dirs) if skip_dirs is not None else DEFAULT_SKIP_DIRS
        self.aliases = dict(aliases) if aliases is not None else dict(ALIASES)
        # app 给定才插入 app 子目录；app=None 时文件位置与老版本一致
        if self.app:
            self._dir = os.path.join(self.base_dir, self.app)
        else:
            self._dir = self.base_dir
        self.file = os.path.join(self._dir, "path_%s.txt" % self.key)
        # 完整路径（含文件名）单独存一个文件，和"目录"记忆分开，互不覆盖。
        # 用途：设置文件 json 需要精确记住"上次那个文件"，不只是它所在目录。
        self.full_file = os.path.join(self._dir, "path_%s_full.txt" % self.key)

    def _is_skipped(self, path):
        p = os.path.normcase(os.path.abspath(path))
        return any(os.path.normcase(s) in p for s in self.skip_dirs)

    def read(self):
        """读上次路径；不存在、已失效、或属于临时目录时返回空串。"""
        try:
            with open(self.file, "r", encoding="utf-8") as fh:
                p = fh.read().strip()
            if not p or not os.path.isdir(p) or self._is_skipped(p):
                return ""
            return p
        except Exception:
            return ""

    def remember(self, path):
        """记住路径。文件夹记自身，文件记父目录；临时目录一律忽略。"""
        if not path:
            return ""
        d = path if os.path.isdir(path) else os.path.dirname(os.path.abspath(path))
        if not d or self._is_skipped(d):
            return ""
        # 防止无效路径退化到盘符根（如 Windows 下传 /nonexistent 会得到 H:\）。
        # 盘符根不该成为文件框默认目录，否则下次打开直接跳到整个硬盘。
        if os.path.isdir(d) and os.path.dirname(os.path.normpath(d)) == os.path.normpath(d):
            return ""
        try:
            os.makedirs(os.path.dirname(self.file), exist_ok=True)
            with open(self.file, "w", encoding="utf-8") as fh:
                fh.write(d)
            return d
        except Exception:
            return ""

    def read_full(self):
        """读上次记住的完整文件路径（含文件名）；文件已失效返回空串。"""
        try:
            with open(self.full_file, "r", encoding="utf-8") as fh:
                p = fh.read().strip()
            if not p or not os.path.isfile(p) or self._is_skipped(p):
                return ""
            return p
        except Exception:
            return ""

    def remember_full(self, path):
        """记住完整文件路径（含文件名）。文件必须存在才记，防止记住失效路径。"""
        if not path or not os.path.isfile(path) or self._is_skipped(path):
            return ""
        try:
            os.makedirs(os.path.dirname(self.full_file), exist_ok=True)
            with open(self.full_file, "w", encoding="utf-8") as fh:
                fh.write(path)
            return path
        except Exception:
            return ""

    def clear(self):
        """清掉这个通道的记忆（目录 + 完整路径，只删自己这两个文件）。"""
        try:
            for f in (self.file, self.full_file):
                if os.path.exists(f):
                    os.remove(f)
            return True
        except Exception:
            return False

    # 别名，方便和 PathMemory 混用
    load = read
    save = remember


class PathMemory:
    """某个软件(app)的路径仓库：任意多个独立通道，跨软件物理隔离。"""

    def __init__(self, base_dir, keys=None, skip_dirs=None, app=None, aliases=None):
        """
        base_dir : 记忆文件存放根目录。
        keys     : None = 允许任意 key（推荐，文件数量不限）；
                   给定序列 = 只允许这些 key（兼容旧版的白名单用法）。
        skip_dirs: 需要过滤的目录片段；None 用默认值。
        app      : 软件名。给定后该软件的所有通道放进独立子目录，跨软件不串台。
                   None 时与老版本行为完全一致（app=None 兼容旧调用）。
        aliases  : 别名映射，默认 folder -> outdir。
        """
        self.base_dir = os.path.abspath(base_dir)
        self.keys = tuple(keys) if keys is not None else None
        self.skip_dirs = tuple(skip_dirs) if skip_dirs is not None else DEFAULT_SKIP_DIRS
        self.app = _safe(app) if app else None
        self.aliases = dict(aliases) if aliases is not None else dict(ALIASES)
        os.makedirs(self.base_dir, exist_ok=True)

    def norm(self, kind):
        """把外部 key 归一到标准 key（folder -> outdir）。"""
        return self.aliases.get(kind, kind)

    def _check(self, kind):
        kind = self.norm(kind)
        if self.keys is not None and kind not in self.keys:
            raise KeyError("未知的路径类型: %s（可用: %s）" % (kind, ", ".join(self.keys)))
        return kind

    def slot(self, kind):
        """拿到某个文件的独立通道（PathSlot）。key 任意，无需预先登记。"""
        kind = self._check(kind)
        return PathSlot(self.base_dir, kind, app=self.app,
                        skip_dirs=self.skip_dirs, aliases=self.aliases)

    def read(self, kind):
        return self.slot(kind).read()

    def remember(self, kind, path):
        return self.slot(kind).remember(path)

    def read_full(self, kind):
        """读某通道记住的完整文件路径（含文件名）。"""
        return self.slot(kind).read_full()

    def remember_full(self, kind, path):
        """记住某通道的完整文件路径（含文件名）。"""
        return self.slot(kind).remember_full(path)

    def clear(self, kind):
        return self.slot(kind).clear()

    def list_keys(self):
        """列出本软件已记住的所有通道 key（便于核对有没有漏记/串台）。"""
        d = os.path.join(self.base_dir, self.app) if self.app else self.base_dir
        out = []
        try:
            for name in os.listdir(d):
                if name.startswith("path_") and name.endswith(".txt") and not name.endswith("_full.txt"):
                    out.append(name[5:-4])
        except Exception:
            pass
        return sorted(out)


def _self_test():
    import tempfile
    root = tempfile.mkdtemp(prefix="pathmem_v2_")

    # 造两个真实存在的目录：文件取父目录 / 文件夹记自身都要用到
    d1 = os.path.join(root, "图纸")
    d2 = os.path.join(root, "模型")
    d3 = os.path.join(root, "输出")
    for d in (d1, d2, d3):
        os.makedirs(d, exist_ok=True)
    f1 = os.path.join(d1, "总图.dxf")

    # 1) 同一软件内多个 key 互不串台（模拟 12 个文件）
    pm = PathMemory(root, app="cad2su")
    for i in range(12):
        pm.remember("key%02d" % i, d1 if i % 2 == 0 else d2)
    for i in range(12):
        expect = d1 if i % 2 == 0 else d2
        assert pm.read("key%02d" % i) == expect, "第 %d 个通道串台了" % i
    assert len(pm.list_keys()) == 12, "通道数量不对"

    # 2) 文件记父目录、文件夹记自身
    pm.remember("cad", f1)
    assert pm.read("cad") == d1, "文件应记住父目录"
    pm.remember("outdir", d3)
    assert pm.read("outdir") == d3, "文件夹应记住自身"
    pm.remember(pm.norm("folder"), d3)
    assert pm.read("outdir") == d3, "folder 别名应映射到 outdir"

    # 3) 跨软件隔离：同名 key 'cad'，两个软件互不覆盖
    other = PathMemory(root, app="cad2sculta")
    other.remember("cad", d2)
    assert other.read("cad") == d2, "软件B 应读到自己的路径"
    assert pm.read("cad") == d1, "软件A 被软件B 覆盖了 —— 跨软件串台！"
    assert pm.slot("cad").file != other.slot("cad").file, "两软件通道文件应不同"

    # 4) 重启后仍有效：新建实例读旧实例写的值
    reopened = PathMemory(root, app="cad2su")
    assert reopened.read("cad") == d1, "重启后应仍记住 CAD 路径"
    assert reopened.read("key00") == d1, "重启后应仍记住其它通道"

    # 5) 临时目录过滤
    tmp_job = os.path.join(root, "out", "_jobs")
    os.makedirs(tmp_job, exist_ok=True)
    pm.remember("bad", tmp_job)
    assert pm.read("bad") == "", "临时目录不该被记住"

    # 6) 恶意 key 不能写穿到别的槽位（路径穿越防护）
    pm.remember("..\\evil", d2)
    assert pm.read("..\\evil") == d2, "清洗后 key 应可用"
    assert not os.path.exists(os.path.join(root, "evil")), "key 不应逃出自己的目录"

    # 6b) 无效路径不能退化到盘符根
    pm.remember("badroot", os.path.join(os.path.splitdrive(root)[0] + os.sep, "__no_such__"))
    assert pm.read("badroot") == "", "无效路径不该退化成盘符根"

    # 7) 独立通道 PathSlot 单独使用也隔离
    s1 = PathSlot(root, "solo", app="appA")
    s2 = PathSlot(root, "solo", app="appB")
    s1.remember(d1)
    s2.remember(d2)
    assert s1.read() == d1 and s2.read() == d2, "独立通道之间串台"

    # 8) 完整路径记忆（含文件名），与目录记忆并存互不覆盖
    cfg_json = os.path.join(d3, "设置.json")
    with open(cfg_json, "w", encoding="utf-8") as fh:
        fh.write("{}")
    pm.remember_full("cfg", cfg_json)
    pm.remember("cfg", d3)                      # 目录记忆同时写
    assert pm.read_full("cfg") == cfg_json, "完整路径应记住含文件名"
    assert pm.read("cfg") == d3, "完整路径不该覆盖目录记忆"
    assert "cfg_full" not in pm.list_keys(), "full 文件不该被当成独立通道"
    assert pm.read_full("cad") == "", "不同通道的完整路径不该串台"

    # 9) 旧调用方式（app=None）依然可用，文件位置与老版本一致
    old = PathMemory(root)
    old.remember("cad", f1)
    assert old.read("cad") == d1
    assert os.path.isfile(os.path.join(root, "path_cad.txt")), "旧版文件位置应保持"

    print("path_memory 自检通过（9 组隔离验证，含跨软件/重启/路径穿越/完整路径）")


if __name__ == "__main__":
    _self_test()
