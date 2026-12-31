# -*- coding: utf-8 -*-
"""
NVBios 功耗 / 电压调节工具
====================
图形界面：选择 BIOS → 输入基础功耗 / 极限功耗（可选：调整电压上限）→
等比例缩放功耗相关字段、按需修改 NVVDD 电压上限 → 生成修改版 ROM + payload →
可选通过 vbios-loader 以驱动注册表 override 方式刷入（重启生效）。

底层调用 nvbios.exe（inspect / fields / edit / verify / normalize）与 vbios-loader.exe。
"""
import os
import sys
import re
import json
import math
import time
import queue
import shutil
import hashlib
import threading
import subprocess
import ctypes
from pathlib import Path

APP_TITLE = "NVBios 功耗/电压调节工具"
APP_VER = "1.1.2"

CREATE_NO_WINDOW = 0x08000000 if os.name == "nt" else 0

DISCLAIMER_TEXT = """【免责声明与风险提示】

1. 本工具通过修改显卡 VBIOS 中的功耗限制字段（并按比例调整相关的连接器 / 插槽 / 输入电流 / NVVDD 阈值字段）以及可选的 NVVDD 电压上限字段（REL/ALT/OV）生成修改版 ROM 与 payload，再借助 vbios-loader 以 NVIDIA 驱动注册表 override 的方式加载，重启 Windows 后生效。

2. 修改后的 VBIOS 未经 NVIDIA 或板卡厂商签名与验证，可能导致显卡不稳定、过热、供电过载、黑屏、无法点亮（变砖）或硬件损坏。超出原厂功耗/电压设定会显著增加供电与散热压力，电压上限提高后实际电压仍取决于 V/F 曲线、功耗与温度限制，但风险自负，请自行评估电源、线材与散热条件。

3. 在某些显卡 / 驱动 / BIOS 版本上，修改后的功耗字段可能不生效，或导致降频、报错、无法引导。请确认所选 BIOS 与目标显卡匹配；建议先用"生成"确认输出无误，并保留原厂 ROM 备份。

4. 使用本工具即表示你已充分理解上述风险，并自愿承担由此产生的一切后果（包括但不限于硬件损坏、数据丢失、保修失效）。作者不对任何直接或间接损失承担责任。

5. 本工具仅供个人学习、研究与硬件折腾使用；请勿用于商业用途或违反当地法律法规的场景。
"""

FAMILY_LABEL = {
    "turing": "Turing (RTX 20 / GTX 16 / CMP)",
    "ampere": "Ampere (RTX 30)",
    "ada": "Ada (RTX 40)",
    "gb20x": "Blackwell (RTX 50)",
}

RATED_RE = re.compile(
    r"^(?:slot_power_rated_w|connector_\d+_power_rated_w|"
    r"slot_current_threshold_rated_ma|connector_\d+_current_threshold_rated_ma|"
    r"input_current_rated_ma|nvvdd_power_threshold_rated_w)$"
)
MAX_RE = re.compile(
    r"^(?:slot_power_max_w|connector_\d+_power_max_w|"
    r"slot_current_threshold_max_ma|connector_\d+_current_threshold_max_ma|"
    r"input_current_max_ma|nvvdd_power_threshold_max_w)$"
)

# 各架构在“REL/ALT 跟随 OV（follow_ov）”模式下，扁平电压字段允许的
# 名义范围（mV）。只有当字段在编辑后的副本里可编辑、且带有 bounds 时，
# 才优先使用字段自身的 bounds；这里用于原厂 ROM（字段只读）时的预览校验。
FOLLOW_OV_RANGES = {
    "turing": (950.0, 1462.0),
    "ampere": (900.0, 1430.0),
    "ada": (830.0, 1560.0),
    "gb20x": (850.0, 1560.0),
}


# ----------------------------------------------------------------------------
# 路径 / 工具
# ----------------------------------------------------------------------------
def _base_dir():
    if getattr(sys, "frozen", False):
        return Path(getattr(sys, "_MEIPASS", os.path.dirname(sys.executable)))
    return Path(__file__).resolve().parent


def _dev_root():
    here = Path(__file__).resolve().parent
    for p in (here, here.parent, here.parent.parent):
        if (p / "nvbios.exe").exists():
            return p
    return here


def _tool(name):
    p = _base_dir() / name
    if p.exists():
        return str(p)
    r = _dev_root()
    if name == "vbios-loader.exe":
        c = r / "loader" / "vbios-loader.exe"
        if c.exists():
            return str(c)
    return str(r / name)


NVB = _tool("nvbios.exe")
LOADER = _tool("vbios-loader.exe")


def _candidate_tmps():
    c = []
    la = os.environ.get("LOCALAPPDATA")
    if la:
        c.append(Path(la) / "NVBiosPowerTool" / "tmp")
    if getattr(sys, "frozen", False):
        c.append(Path(sys.executable).resolve().parent / "NVBiosPowerTool_tmp")
    else:
        c.append(Path(__file__).resolve().parent / "NVBiosPowerTool_tmp")
    c.append(Path.cwd() / "NVBiosPowerTool_tmp")
    c.append(_dev_root().parent / "tmp")
    return c


def _pick_tmp():
    """选一个 nvbios.exe（PyInstaller onefile）能成功解压的临时目录。"""
    for d in _candidate_tmps():
        try:
            d.mkdir(parents=True, exist_ok=True)
        except OSError:
            continue
        if not Path(NVB).exists():
            return d
        env = os.environ.copy()
        env["TMP"] = str(d)
        env["TEMP"] = str(d)
        try:
            p = subprocess.run([NVB, "-h"], capture_output=True, env=env,
                               creationflags=CREATE_NO_WINDOW, timeout=60)
            if p.returncode == 0:
                return d
        except Exception:
            continue
    cands = _candidate_tmps()
    return cands[0]


TMPDIR = _pick_tmp()


class ToolErr(Exception):
    pass


def run_tool(exe, args, timeout=300):
    exe = str(exe)
    if not Path(exe).exists():
        return 127, "", f"找不到可执行文件: {exe}"
    env = os.environ.copy()
    env["TMP"] = str(TMPDIR)
    env["TEMP"] = str(TMPDIR)
    try:
        p = subprocess.run(
            [exe] + [str(a) for a in args],
            capture_output=True,
            env=env,
            creationflags=CREATE_NO_WINDOW,
            timeout=timeout,
        )
    except subprocess.TimeoutExpired:
        return 124, "", "命令执行超时"
    except OSError as e:
        return 126, "", f"无法启动 {exe}: {e}"
    out = p.stdout.decode("utf-8", "replace") if p.stdout else ""
    err = p.stderr.decode("utf-8", "replace") if p.stderr else ""
    return p.returncode, out, err


def parse_json(text):
    text = (text or "").strip()
    if not text:
        return None
    try:
        return json.loads(text)
    except Exception:
        pass
    starts = [i for i in (text.find("{"), text.find("[")) if i >= 0]
    if not starts:
        return None
    i = min(starts)
    j = max(text.rfind("}"), text.rfind("]"))
    if j <= i:
        return None
    try:
        return json.loads(text[i:j + 1])
    except Exception:
        return None


def disclaimer_marker_path():
    """本机免责声明确认标记（按 Windows 用户保存在 LOCALAPPDATA）。"""
    base = os.environ.get("LOCALAPPDATA")
    d = Path(base) / "NVBiosPowerTool" if base else Path.home() / ".NVBiosPowerTool"
    return d / "disclaimer_accepted.json"


def disclaimer_accepted():
    try:
        p = disclaimer_marker_path()
        if not p.exists():
            return False
        with open(p, "r", encoding="utf-8") as fh:
            data = json.load(fh)
        return isinstance(data, dict) and data.get("accepted") is True and data.get("app") == APP_TITLE
    except Exception:
        return False


def mark_disclaimer_accepted():
    try:
        p = disclaimer_marker_path()
        p.parent.mkdir(parents=True, exist_ok=True)
        tmp = p.with_name(p.name + ".tmp")
        data = {
            "accepted": True,
            "app": APP_TITLE,
            "version": APP_VER,
            "accepted_at": time.strftime("%Y-%m-%dT%H:%M:%S"),
        }
        with open(tmp, "w", encoding="utf-8") as fh:
            json.dump(data, fh, ensure_ascii=False, indent=2)
        os.replace(str(tmp), str(p))
        return True
    except Exception:
        return False


def error_text(out, err, rc):
    j = parse_json(out)
    if isinstance(j, dict):
        e = j.get("error")
        if isinstance(e, dict):
            return f"{e.get('code', 'ERROR')}: {e.get('message', '')}"
        if isinstance(e, str):
            return e
        if j.get("message"):
            return str(j.get("message"))
    t = (err or out or "").strip()
    if len(t) > 600:
        t = t[-600:]
    return t if t else f"exit code {rc}"


def is_admin():
    try:
        return bool(ctypes.windll.shell32.IsUserAnAdmin())
    except Exception:
        return False


# ----------------------------------------------------------------------------
# 核心逻辑
# ----------------------------------------------------------------------------
def fmt_num(v):
    if isinstance(v, bool):
        return str(v)
    if isinstance(v, float):
        if abs(v - round(v)) < 1e-9:
            return str(int(round(v)))
        return ("%.4f" % v).rstrip("0").rstrip(".")
    return str(v)


def inspect_rom(path):
    rc, out, err = run_tool(NVB, ["inspect", path, "--json"])
    j = parse_json(out)
    if rc != 0 or not isinstance(j, dict) or not j.get("ok"):
        raise ToolErr("inspect 失败: " + error_text(out, err, rc))
    return j.get("result", {})


def fields_rom(path):
    rc, out, err = run_tool(NVB, ["fields", path, "--json"])
    j = parse_json(out)
    if rc != 0 or not isinstance(j, dict) or not j.get("ok"):
        raise ToolErr("fields 失败: " + error_text(out, err, rc))
    res = j.get("result", {})
    return res.get("fields", []), res.get("architecture", {})


def build_plan(fields, base_w, max_w):
    """根据当前字段值计算等比例缩放方案。"""
    by = {f.get("key"): f for f in fields}
    for need in ("power_default_w", "power_max_w"):
        f = by.get(need)
        if not f or not f.get("editable") or not isinstance(f.get("current"), (int, float)):
            raise ToolErr("该 BIOS 未识别到可编辑的 %s 字段，暂不支持" % need)
    stock_b = float(by["power_default_w"]["current"])
    stock_m = float(by["power_max_w"]["current"])
    if stock_b <= 0 or stock_m <= 0:
        raise ToolErr("原始功耗字段异常（<=0），无法缩放")
    rb = float(base_w) / stock_b
    rm = float(max_w) / stock_m
    plan = {"power_default_w": int(base_w), "power_max_w": int(max_w)}
    for f in fields:
        k = f.get("key") or ""
        cur = f.get("current")
        if k in ("power_default_w", "power_max_w"):
            continue
        if not f.get("editable"):
            continue
        if not isinstance(cur, (int, float)) or isinstance(cur, bool) or cur <= 0:
            continue
        if RATED_RE.match(k):
            ratio = rb
        elif MAX_RE.match(k):
            ratio = rm
        else:
            continue
        v = float(cur) * ratio
        if isinstance(cur, float) and abs(cur - round(cur)) > 1e-9:
            v = round(v, 3)  # 浮点字段（如 nvvdd_power_threshold_*_w）
        else:
            v = int(math.floor(v + 0.5))
            if v < 1:
                v = 1
        hw = (f.get("bounds") or {}).get("hardware_safe_maximum")
        if hw is not None and v > hw:
            raise ToolErr("字段 %s 新值 %s 超出硬件安全上限 %s" % (k, fmt_num(v), fmt_num(hw)))
        plan[k] = v
    return plan


def _fval(v):
    if isinstance(v, bool) or v is None:
        return None
    try:
        x = float(v)
    except (TypeError, ValueError):
        return None
    return x if math.isfinite(x) else None


def parse_voltage(value):
    """解析电压上限输入（mV），返回 int 或带小数的 float。"""
    if value is None:
        raise ToolErr("请输入电压上限（mV）")
    s = str(value).strip()
    if not s:
        raise ToolErr("请输入电压上限（mV）")
    try:
        v = float(s)
    except (TypeError, ValueError):
        raise ToolErr("电压上限必须为数字（mV）")
    if not math.isfinite(v) or v <= 0:
        raise ToolErr("电压上限必须为正数（mV）")
    if v > 3000:
        raise ToolErr("电压上限 %s mV 过大（单卡 NVVDD 通常 ≤ 1560 mV）" % fmt_num(v))
    return int(round(v)) if abs(v - round(v)) < 1e-9 else round(v, 3)


def voltage_plan(fields, target_mv, family=None):
    """构建 NVVDD 电压上限调整方案。

    返回 dict:
      mode: "follow_ov"（REL/ALT 跟随 OV，扁平上限）或 "fixed"（直接改 REL/ALT 固定值）
      switch_needed: 是否需要先把 nvvdd_rel_alt_follow_ov 从 0 写成 1
      first / second: 分步 edit 的字段字典（switch 与 voltage 字段必须分开编辑）
      lines: 预览/日志文本

    注意：nvbios 对 nvvdd_rel_alt_follow_ov 与电压字段要求 SEPARATE_EDIT_REQUIRED，
    因此先改开关、重新读取副本字段，再改 nvvdd_rel_alt_follow_ov_mv。
    """
    target = parse_voltage(target_mv)
    by = {f.get("key"): f for f in fields}
    sw = by.get("nvvdd_rel_alt_follow_ov")
    flat = by.get("nvvdd_rel_alt_follow_ov_mv")
    sw_cur = _fval(sw.get("current")) if sw else None
    sw_on = sw is not None and sw_cur == 1.0
    sw_can_on = bool(sw and sw.get("editable"))
    flat_editable = bool(flat and flat.get("editable"))

    if (sw_on and flat_editable) or (not sw_on and sw_can_on and flat is not None):
        lo = hi = None
        if flat_editable:
            b = flat.get("bounds") or {}
            lo = _fval(b.get("minimum"))
            hi = _fval(b.get("maximum"))
        if lo is None or hi is None:
            fam_range = FOLLOW_OV_RANGES.get((family or "").lower())
            if fam_range:
                lo, hi = fam_range
        if lo is not None and target < lo:
            raise ToolErr("电压上限 %s mV 低于该架构跟随 OV 可设下限 %s mV" % (fmt_num(target), fmt_num(lo)))
        if hi is not None and target > hi:
            raise ToolErr("电压上限 %s mV 超过该架构跟随 OV 可设上限 %s mV" % (fmt_num(target), fmt_num(hi)))
        flat_cur = _fval(flat.get("current")) if flat else None
        lines = []
        if sw_on:
            first = {"nvvdd_rel_alt_follow_ov_mv": target}
            second = {}
            switch_needed = False
            lines.append("[电压上限] 目标 %s mV（follow_ov 已开启）" % fmt_num(target))
            lines.append("  %-32s %10s  →  %s" % (
                "nvvdd_rel_alt_follow_ov_mv",
                fmt_num(flat_cur) if flat_cur is not None else "?",
                fmt_num(target)))
        else:
            first = {"nvvdd_rel_alt_follow_ov": 1}
            second = {"nvvdd_rel_alt_follow_ov_mv": target}
            switch_needed = True
            lines.append("[电压上限] 目标 %s mV（分两步编辑）" % fmt_num(target))
            lines.append("  步骤1 %-30s %10s  →  1   （REL/ALT 指向 OV，不可逆；请保留原厂 ROM）" % (
                "nvvdd_rel_alt_follow_ov",
                fmt_num(sw_cur) if sw_cur is not None else "0"))
            lines.append("  步骤2 %-30s %10s  →  %s" % (
                "nvvdd_rel_alt_follow_ov_mv",
                fmt_num(flat_cur) if flat_cur is not None else "?",
                fmt_num(target)))
        lines.append("  说明: 这是电压上限（REL=ALT=OV）；实际运行电压仍受 V/F 曲线、功耗墙、温度墙限制。")
        return {"mode": "follow_ov", "target": target, "switch_needed": switch_needed,
                "first": first, "second": second, "lo": lo, "hi": hi, "lines": lines}

    # 回退：直接设置固定 REL/ALT 上限（适用于没有 follow_ov 开关的 ROM）
    fixed = {}
    lines = []
    for key in ("nvvdd_rel_fixed_mv", "nvvdd_alt_fixed_mv"):
        f = by.get(key)
        if not f or not f.get("editable"):
            continue
        b = f.get("bounds") or {}
        lo = _fval(b.get("minimum"))
        hi = _fval(b.get("maximum"))
        cur = _fval(f.get("current"))
        if lo is not None and target < lo:
            raise ToolErr("电压上限 %s mV 低于 %s 可设下限 %s mV" % (
                fmt_num(target), key, fmt_num(lo)))
        if hi is not None and target > hi:
            raise ToolErr("电压上限 %s mV 超过 %s 可设上限 %s mV（该 ROM 未提供可用的 follow_ov 扩展）" % (
                fmt_num(target), key, fmt_num(hi)))
        fixed[key] = target
        lines.append("  %-32s %10s  →  %s" % (
            key, fmt_num(cur) if cur is not None else "?", fmt_num(target)))
    if not fixed:
        raise ToolErr("该 ROM 未识别到可编辑的电压上限字段（REL/ALT/OV），不支持电压上限调整")
    lines.insert(0, "[电压上限] 目标 %s mV（固定 REL/ALT 模式，未启用 follow_ov）" % fmt_num(target))
    lines.append("  说明: 实际运行电压仍受 V/F 曲线、功耗墙、温度墙限制。")
    return {"mode": "fixed", "target": target, "switch_needed": False,
            "first": fixed, "second": {}, "lo": None, "hi": None, "lines": lines}


def _unlink(p):
    try:
        if p and os.path.exists(p):
            os.remove(p)
    except OSError:
        pass


def _sha256_file(path):
    h = hashlib.sha256()
    with open(path, "rb") as fh:
        for chunk in iter(lambda: fh.read(1 << 20), b""):
            h.update(chunk)
    return h.hexdigest()


def edit_rom(src, dst, plan):
    args = ["edit", str(src), str(dst), "--json"]
    for k, v in plan.items():
        args += ["--set", "%s=%s" % (k, fmt_num(v))]
    rc, out, err = run_tool(NVB, args)
    j = parse_json(out)
    if rc != 0 or not isinstance(j, dict) or not j.get("ok"):
        raise ToolErr("edit 失败: " + error_text(out, err, rc))
    return j


def verify_rom(path):
    rc, out, err = run_tool(NVB, ["verify", str(path), "--json"])
    j = parse_json(out)
    if rc != 0 or not isinstance(j, dict) or not j.get("ok"):
        raise ToolErr("verify 失败: " + error_text(out, err, rc))
    return j


def normalize_payload(rom, payload, family):
    fam = (family or "").lower()
    if fam == "ada":
        cands = ["ada-relocated-v2", "ada-relocated-v1", None]
    elif fam == "ampere":
        cands = [None, "ampere-relocated-v1"]
    elif fam == "turing":
        cands = [None, "turing-e0-end-v1"]
    else:
        cands = [None]
    errs = []
    for rep in cands:
        try:
            if os.path.exists(payload):
                os.remove(payload)
        except OSError:
            pass
        args = ["normalize", str(rom), str(payload), "--json"]
        if rep:
            args += ["--representation", rep]
        rc, out, err = run_tool(NVB, args)
        j = parse_json(out)
        if rc == 0 and isinstance(j, dict) and j.get("ok") and os.path.exists(payload) and os.path.getsize(payload) > 0:
            return rep or "(默认)"
        errs.append("%s: %s" % (rep or "(默认)", error_text(out, err, rc)))
    raise ToolErr("normalize 失败:\n" + "\n".join(errs))


def generate(src, base_w, max_w, voltage_mv=None, log=None):
    """生成修改版 ROM + payload（可选电压上限）。返回结果 dict。"""
    msgs = []

    def say(s):
        msgs.append(s)
        if log:
            try:
                log(s)
            except Exception:
                pass

    src = str(Path(src))
    if not os.path.isfile(src):
        raise ToolErr("找不到 BIOS 文件: %s" % src)
    try:
        base_w = int(base_w)
        max_w = int(max_w)
    except (TypeError, ValueError):
        raise ToolErr("功耗必须为整数")
    if base_w <= 0 or max_w <= 0:
        raise ToolErr("功耗必须为正整数")
    if max_w < base_w:
        raise ToolErr("极限功耗必须 ≥ 基础功耗")

    info = inspect_rom(src)
    arch = info.get("architecture", {}) or {}
    family = arch.get("family", "")
    product = arch.get("product", "")
    if not family:
        raise ToolErr("无法识别该 ROM 的架构（inspect 未返回 family）")
    in_scope = arch.get("in_scope")
    say("[识别] 产品: %s | 架构: %s (%s)%s" % (
        product or "未知", family, FAMILY_LABEL.get(family, family),
        "" if in_scope in (None, True) else " | 注意: in_scope=False"))

    fields, arch2 = fields_rom(src)
    if arch2 and arch2.get("family"):
        family = arch2.get("family") or family
        product = arch2.get("product") or product
    plan = build_plan(fields, base_w, max_w)
    vp = None
    if voltage_mv is not None and str(voltage_mv).strip() != "":
        vp = voltage_plan(fields, voltage_mv, family)

    outdir = Path(src).parent / "output"
    outdir.mkdir(parents=True, exist_ok=True)
    stem = Path(src).stem
    suffix = "%dW_%dW" % (base_w, max_w)
    if vp is not None:
        suffix += "_V%smV" % fmt_num(vp["target"])
    out_rom = outdir / ("%s_%s.rom" % (stem, suffix))
    out_bin = outdir / ("%s_%s_payload.bin" % (stem, suffix))
    bak = outdir / ("%s_original.bak.rom" % stem)
    report_path = outdir / ("%s_%s_report.json" % (stem, suffix))

    if not bak.exists():
        shutil.copy2(src, bak)
        say("[备份] 原文件已备份: %s" % bak)

    say("[编辑] 目标: 基础 %d W / 极限 %d W（等比例缩放 %d 个字段）" % (base_w, max_w, len(plan)))
    by = {f.get("key"): f for f in fields}
    for k, v in plan.items():
        say("    %-38s %s → %s" % (k, fmt_num(by.get(k, {}).get("current")), fmt_num(v)))
    if vp is not None:
        for line in vp["lines"]:
            say(line)

    stage_files = []
    try:
        _unlink(str(out_rom))
        if vp is None:
            edit_rom(src, str(out_rom), plan)
        else:
            # 第一步：只改功耗字段（单独一个 edit，避免与其他约束冲突）
            stage1 = outdir / ("%s_%s_stage1.rom" % (stem, suffix))
            _unlink(str(stage1))
            edit_rom(src, str(stage1), plan)
            stage_files.append(stage1)
            cur = str(stage1)
            if vp["switch_needed"]:
                # 第二步：单独启用 follow_ov（不可与该开关值同一次 edit）
                stage2 = outdir / ("%s_%s_stage2.rom" % (stem, suffix))
                _unlink(str(stage2))
                edit_rom(cur, str(stage2), vp["first"])
                stage_files.append(stage2)
                cur = str(stage2)
                fields2, _arch2 = fields_rom(cur)
                vp2 = voltage_plan(fields2, vp["target"], family)
                if not vp2.get("first") or vp2.get("switch_needed"):
                    raise ToolErr("启用 follow_ov 后未能重新识别可编辑的电压字段")
                final_v = vp2["first"]
                say("[电压] 步骤1: nvvdd_rel_alt_follow_ov=1 已写入副本")
                say("[电压] 步骤2: nvvdd_rel_alt_follow_ov_mv → %s mV" % fmt_num(vp["target"]))
            else:
                final_v = vp["first"]
                if vp["mode"] == "follow_ov":
                    say("[电压] nvvdd_rel_alt_follow_ov_mv → %s mV（follow_ov 已开启）" % fmt_num(vp["target"]))
                else:
                    say("[电压] 固定 REL/ALT 上限 → %s mV" % fmt_num(vp["target"]))
            # 最后一步：写电压字段到最终 ROM
            edit_rom(cur, str(out_rom), final_v)
    finally:
        for sf in stage_files:
            _unlink(str(sf))

    verify_rom(str(out_rom))
    say("[校验] ROM 校验通过: %s" % out_rom)

    rep = normalize_payload(str(out_rom), str(out_bin), family)
    say("[payload] 已生成 (%s): %s (%d 字节)" % (rep, out_bin, os.path.getsize(out_bin)))

    report = {
        "app": APP_TITLE, "version": APP_VER,
        "source": src, "source_sha256": _sha256_file(src),
        "output_rom": str(out_rom), "output_rom_sha256": _sha256_file(out_rom),
        "payload": str(out_bin), "payload_sha256": _sha256_file(out_bin),
        "payload_representation": rep,
        "family": family, "product": product,
        "base_w": base_w, "max_w": max_w,
        "plan": plan,
        "voltage_mv": vp["target"] if vp is not None else None,
        "voltage_mode": vp["mode"] if vp is not None else None,
        "voltage_switch_added": bool(vp and vp.get("switch_needed")),
        "voltage_steps": ([vp["first"], vp["second"]] if (vp and vp.get("switch_needed")) else ([vp["first"]] if vp else [])),
        "created": time.strftime("%Y-%m-%d %H:%M:%S"),
    }
    with open(report_path, "w", encoding="utf-8") as fh:
        json.dump(report, fh, ensure_ascii=False, indent=2)
    say("[完成] 参数报告: %s" % report_path)
    return {
        "rom": str(out_rom), "payload": str(out_bin), "backup": str(bak),
        "report": str(report_path), "family": family, "product": product,
        "representation": rep, "plan": plan, "log": msgs,
        "voltage_mv": vp["target"] if vp is not None else None,
        "voltage_mode": vp["mode"] if vp is not None else None,
    }


def loader_status():
    rc, out, err = run_tool(LOADER, ["status", "--json"])
    j = parse_json(out)
    if rc == 0 and isinstance(j, list):
        return j
    # 有些版本可能包一层 {"ok": true, "result": [...]}
    if isinstance(j, dict):
        for k in ("result", "gpus", "devices", "items"):
            v = j.get(k)
            if isinstance(v, list):
                return v
    raise ToolErr("vbios-loader status 失败: " + error_text(out, err, rc))


SELFTEST: "list[str]" = []


def selftest(rom, base, maxw, outdir, voltage=None):
    outdir = Path(outdir)
    outdir.mkdir(parents=True, exist_ok=True)
    result = {"ok": False}
    try:
        copy = outdir / ("selftest_in_" + Path(rom).name)
        shutil.copy2(rom, copy)
        res = generate(str(copy), int(base), int(maxw), voltage)
        result.update({"ok": True, "result": res})
    except Exception as e:
        result.update({"ok": False, "error": "%s: %s" % (type(e).__name__, e)})
    with open(outdir / "selftest_result.json", "w", encoding="utf-8") as fh:
        json.dump(result, fh, ensure_ascii=False, indent=2)
    return result["ok"]


def _elevate():
    """以管理员身份重新启动本程序。"""
    if getattr(sys, "frozen", False):
        exe = sys.executable
        args = sys.argv[1:]
    else:
        exe = sys.executable
        args = [os.path.abspath(sys.argv[0])] + sys.argv[1:]
    params = " ".join('"%s"' % a for a in args if a != "--elevated")
    params = ('--elevated ' + params).strip()
    try:
        r = ctypes.windll.shell32.ShellExecuteW(None, "runas", exe, params, None, 1)
        return r > 32
    except Exception:
        return False


# ----------------------------------------------------------------------------
# GUI
# ----------------------------------------------------------------------------
def main_gui():
    import tkinter as tk
    from tkinter import ttk, filedialog, messagebox

    class App(tk.Tk):
        def __init__(self):
            super().__init__()
            self.title("%s v%s" % (APP_TITLE, APP_VER))
            self.geometry("920x780")
            self.minsize(840, 700)
            self.font = ("Microsoft YaHei UI", 9)
            self.font_b = ("Microsoft YaHei UI", 9, "bold")
            self.font_small = ("Microsoft YaHei UI", 8)
            try:
                self.option_add("*Font", self.font)
            except Exception:
                pass
            try:
                st = ttk.Style(self)
                st.theme_use("vista")
            except Exception:
                pass

            self.fields = []
            self.arch = {}
            self.source_path = ""
            self.gpus = []
            self.busy = False
            self.last_result = None

            self.var_file = tk.StringVar()
            self.var_info = tk.StringVar(value="未选择 BIOS 文件")
            self.var_stock = tk.StringVar(value="原始功耗: -")
            self.var_gpu = tk.StringVar()
            self.var_base = tk.StringVar()
            self.var_max = tk.StringVar()
            self.var_volt_on = tk.BooleanVar(value=False)
            self.var_volt = tk.StringVar()
            self.var_volt_info = tk.StringVar(value="原始电压上限: -")
            self.var_admin = tk.StringVar(value="权限: " + ("管理员" if is_admin() else "标准用户（刷入需管理员）"))

            pad = {"padx": 8, "pady": 4}
            # --- 顶部：文件 ---
            top = ttk.Frame(self)
            top.pack(fill="x", **pad)
            ttk.Label(top, text="BIOS 文件:").grid(row=0, column=0, sticky="w")
            ttk.Entry(top, textvariable=self.var_file, width=70).grid(row=0, column=1, sticky="ew", padx=6)
            ttk.Button(top, text="浏览...", command=self.on_browse).grid(row=0, column=2)
            ttk.Button(top, text="重新读取", command=self.on_reload).grid(row=0, column=3, padx=(6, 0))
            top.columnconfigure(1, weight=1)
            ttk.Label(top, textvariable=self.var_info, foreground="#1f4e79").grid(row=1, column=0, columnspan=4, sticky="w", pady=(4, 0))
            ttk.Label(top, textvariable=self.var_stock, foreground="#333333").grid(row=2, column=0, columnspan=4, sticky="w")
            ttk.Label(top, text="支持架构：Turing / Ampere / Ada / Blackwell（GTX 16 系、RTX 20/30/40/50 系）；GTX 10 系 (Pascal) 底层编辑器不支持。",
                      foreground="#777777", font=self.font_small).grid(row=3, column=0, columnspan=4, sticky="w")

            # --- GPU ---
            gpuf = ttk.LabelFrame(self, text="目标 GPU（vbios-loader status）")
            gpuf.pack(fill="x", **pad)
            self.cmb_gpu = ttk.Combobox(gpuf, textvariable=self.var_gpu, state="readonly", width=76)
            self.cmb_gpu.grid(row=0, column=0, sticky="ew", padx=6, pady=6)
            ttk.Button(gpuf, text="刷新 GPU 列表", command=lambda: self.refresh_gpus(True)).grid(row=0, column=1, padx=6)
            ttk.Label(gpuf, textvariable=self.var_admin, foreground="#555555").grid(row=0, column=2, padx=6)
            ttk.Button(gpuf, text="以管理员重启", command=self.on_elevate).grid(row=0, column=3, padx=(0, 6))
            gpuf.columnconfigure(0, weight=1)

            # --- 功耗输入 ---
            pw = ttk.LabelFrame(self, text="功耗目标（等比例缩放）")
            pw.pack(fill="x", **pad)
            ttk.Label(pw, text="基础功耗（默认功耗墙）:").grid(row=0, column=0, sticky="w", padx=6, pady=6)
            self.ent_base = ttk.Entry(pw, textvariable=self.var_base, width=10)
            self.ent_base.grid(row=0, column=1, sticky="w", padx=4)
            ttk.Label(pw, text="W").grid(row=0, column=2, sticky="w")
            ttk.Label(pw, text="极限功耗（最大上限）:").grid(row=0, column=3, sticky="w", padx=(24, 6), pady=6)
            self.ent_max = ttk.Entry(pw, textvariable=self.var_max, width=10)
            self.ent_max.grid(row=0, column=4, sticky="w", padx=4)
            ttk.Label(pw, text="W").grid(row=0, column=5, sticky="w")
            ttk.Checkbutton(pw, text="调整电压上限（REL=ALT=OV 跟随 OV）",
                            variable=self.var_volt_on, command=self._on_volt_toggle).grid(
                                row=1, column=0, columnspan=2, sticky="w", padx=6, pady=4)
            self.ent_volt = ttk.Entry(pw, textvariable=self.var_volt, width=10, state="disabled")
            self.ent_volt.grid(row=1, column=2, sticky="w", padx=4)
            ttk.Label(pw, text="mV").grid(row=1, column=3, sticky="w")
            ttk.Label(pw, textvariable=self.var_volt_info, foreground="#666666",
                      font=self.font_small).grid(row=1, column=4, columnspan=2, sticky="w", padx=(6, 0))
            ttk.Label(pw, text="功耗: 整数、极限 ≥ 基础；电压: 勾选后填目标 mV（可用时自动启用 follow_ov 并单独编辑，不可逆，需保留原厂 ROM）。实际运行电压仍受 V/F 曲线、功耗与温度限制。",
                      foreground="#666666", font=self.font_small).grid(row=2, column=0, columnspan=6, sticky="w", padx=6, pady=(0, 6))

            # --- 预览 ---
            pf = ttk.LabelFrame(self, text="修改预览（字段  原值 → 新值）")
            pf.pack(fill="both", expand=False, **pad)
            self.preview = tk.Text(pf, height=10, wrap="none", font=("Consolas", 9))
            psb = ttk.Scrollbar(pf, orient="vertical", command=self.preview.yview)
            self.preview.configure(yscrollcommand=psb.set)
            self.preview.pack(side="left", fill="both", expand=True, padx=(6, 0), pady=6)
            psb.pack(side="right", fill="y", padx=(0, 6), pady=6)
            self.preview.config(state="disabled")

            # --- 按钮 ---
            bf = ttk.Frame(self)
            bf.pack(fill="x", **pad)
            self.btn_gen = ttk.Button(bf, text="生成 ROM + payload", command=self.on_generate)
            self.btn_gen.pack(side="left", padx=4)
            self.btn_flash = ttk.Button(bf, text="生成并刷入（重启生效）", command=self.on_flash)
            self.btn_flash.pack(side="left", padx=4)
            self.btn_unload = ttk.Button(bf, text="卸载 override（恢复原厂）", command=self.on_unload)
            self.btn_unload.pack(side="left", padx=4)
            self.btn_open = ttk.Button(bf, text="打开输出目录", command=self.on_open_out)
            self.btn_open.pack(side="left", padx=4)

            # --- 日志 ---
            lf = ttk.LabelFrame(self, text="日志")
            lf.pack(fill="both", expand=True, **pad)
            self.logbox = tk.Text(lf, height=12, wrap="word", state="disabled", font=("Consolas", 9))
            lsb = ttk.Scrollbar(lf, orient="vertical", command=self.logbox.yview)
            self.logbox.configure(yscrollcommand=lsb.set)
            self.logbox.pack(side="left", fill="both", expand=True, padx=(6, 0), pady=6)
            lsb.pack(side="right", fill="y", padx=(0, 6), pady=6)

            # --- 底部免责声明 ---
            ttk.Label(self, text="⚠ 免责声明：修改 VBIOS 存在变砖/硬件损坏风险，使用本工具即表示你已阅读并同意启动时的免责声明，后果自负。",
                      foreground="#a33", font=self.font_small).pack(fill="x", padx=10, pady=(0, 6))

            self.var_base.trace_add("write", lambda *a: self._update_preview())
            self.var_max.trace_add("write", lambda *a: self._update_preview())
            self.var_volt.trace_add("write", lambda *a: self._update_preview())

            self._set_busy(False)
            self.protocol("WM_DELETE_WINDOW", self._on_close)

        # ---------------- 免责声明 ----------------
        def ask_disclaimer(self):
            if disclaimer_accepted():
                return True
            top = tk.Toplevel(self)
            top.title("免责声明与风险提示")
            top.transient(self)
            top.grab_set()
            top.resizable(False, False)
            fr = ttk.Frame(top, padding=12)
            fr.pack(fill="both", expand=True)
            txt = tk.Text(fr, width=86, height=27, wrap="word", font=self.font)
            txt.insert("1.0", DISCLAIMER_TEXT)
            txt.config(state="disabled")
            txt.pack(fill="both", expand=True)
            agree = tk.BooleanVar(value=False)
            result = {"ok": False}

            def refresh():
                btn_ok.config(state="normal" if agree.get() else "disabled")

            def do_ok():
                mark_disclaimer_accepted()
                result["ok"] = True
                top.destroy()

            def do_no():
                result["ok"] = False
                top.destroy()

            bar = ttk.Frame(fr)
            bar.pack(fill="x", pady=(10, 0))
            ttk.Checkbutton(bar, text="我已阅读并同意上述免责声明与风险提示（本机仅首次确认）", variable=agree, command=refresh).pack(side="left")
            btn_ok = ttk.Button(bar, text="同意并继续", command=do_ok, state="disabled")
            btn_ok.pack(side="right", padx=(6, 0))
            ttk.Button(bar, text="退出", command=do_no).pack(side="right")
            top.protocol("WM_DELETE_WINDOW", do_no)
            top.update_idletasks()
            try:
                x = self.winfo_rootx() + (self.winfo_width() - top.winfo_width()) // 2
                y = self.winfo_rooty() + (self.winfo_height() - top.winfo_height()) // 3
                top.geometry("+%d+%d" % (max(x, 0), max(y, 0)))
            except Exception:
                pass
            self.wait_window(top)
            return result["ok"]

        def _on_close(self):
            if self.busy:
                if not messagebox.askyesno(APP_TITLE, "仍在处理中，确定退出？"):
                    return
            self.destroy()

        # ---------------- 日志 / 状态 ----------------
        def _log(self, msg):
            try:
                self.logbox.config(state="normal")
                self.logbox.insert("end", msg.rstrip("\n") + "\n")
                self.logbox.see("end")
                self.logbox.config(state="disabled")
            except Exception:
                pass

        def _set_busy(self, busy):
            self.busy = busy
            st = "disabled" if busy else "normal"
            for b in (self.btn_gen, self.btn_flash, self.btn_unload, self.btn_open):
                try:
                    b.config(state=st)
                except Exception:
                    pass
            try:
                self.config(cursor="watch" if busy else "")
            except Exception:
                pass

        def _run_async(self, fn, done):
            if self.busy:
                return
            self._set_busy(True)
            q = queue.Queue()

            def worker():
                try:
                    q.put(("ok", fn()))
                except Exception as e:
                    q.put(("err", e))

            threading.Thread(target=worker, daemon=True).start()

            def poll():
                try:
                    kind, val = q.get_nowait()
                except queue.Empty:
                    self.after(100, poll)
                    return
                self._set_busy(False)
                done(kind, val)

            self.after(100, poll)

        # ---------------- GPU ----------------
        def refresh_gpus(self, notice=False):
            def job():
                return loader_status()

            def done(kind, val):
                if kind == "err":
                    self.gpus = []
                    self.cmb_gpu["values"] = []
                    self.var_gpu.set("")
                    self._log("[GPU] 读取失败: %s" % val)
                    return
                self.gpus = val or []
                labels = []
                for g in self.gpus:
                    try:
                        labels.append("%s: %s  [%s @ %s]" % (g.get("index"), g.get("name"), g.get("pci_id", "?"), g.get("location", "?")))
                    except Exception:
                        labels.append(str(g))
                self.cmb_gpu["values"] = labels
                if labels:
                    self.var_gpu.set(labels[0])
                    self._log("[GPU] 检测到 %d 张 NVIDIA 显卡: %s" % (len(labels), "; ".join(labels)))
                else:
                    self.var_gpu.set("")
                    self._log("[GPU] 未检测到 NVIDIA 显卡")
                if notice:
                    self._log("[GPU] 列表已刷新")

            self._run_async(job, done)

        def _selected_gpu(self):
            if not self.gpus:
                return None
            sel = self.var_gpu.get()
            for i, g in enumerate(self.gpus):
                try:
                    lbl = "%s: %s  [%s @ %s]" % (g.get("index"), g.get("name"), g.get("pci_id", "?"), g.get("location", "?"))
                except Exception:
                    lbl = str(g)
                if lbl == sel:
                    return g
            return self.gpus[0]

        # ---------------- 文件读取 ----------------
        def on_browse(self):
            p = filedialog.askopenfilename(title="选择 VBIOS ROM", filetypes=[("VBIOS ROM", "*.rom"), ("所有文件", "*.*")])
            if p:
                self.var_file.set(p)
                self.on_reload()

        def on_reload(self):
            p = self.var_file.get().strip().strip('"')
            if not p:
                messagebox.showwarning(APP_TITLE, "请先选择 BIOS 文件")
                return
            if not os.path.isfile(p):
                messagebox.showerror(APP_TITLE, "文件不存在:\n%s" % p)
                return
            self.source_path = p
            self.var_info.set("读取中...")
            self.fields = []
            self.arch = {}
            self._update_preview()

            def job():
                info = inspect_rom(p)
                fields, arch = fields_rom(p)
                return info, fields, arch

            def done(kind, val):
                if kind == "err":
                    self.var_info.set("读取失败（请确认是有效的 NVIDIA VBIOS；GTX 10 系 Pascal 不支持）")
                    self._log("[文件] 读取失败: %s" % val)
                    messagebox.showerror(
                        APP_TITLE,
                        "读取 BIOS 失败:\n%s\n\n提示：底层 nvbios 仅支持 Turing / Ampere / Ada / Blackwell（GTX 16 系、RTX 20/30/40/50 系）；GTX 10 系 (Pascal) 不在支持范围。" % (val,))
                    return
                info, fields, arch = val
                self.fields = fields or []
                self.arch = arch or {}
                fam = self.arch.get("family", "?")
                prod = self.arch.get("product", "未知")
                in_scope = self.arch.get("in_scope")
                self.var_info.set("识别: %s | 架构: %s | 可编辑字段: %d%s" % (
                    prod, FAMILY_LABEL.get(fam, fam), len(self.fields),
                    "" if in_scope in (None, True) else "  ⚠ in_scope=False"))
                by = {f.get("key"): f for f in self.fields}
                db = by.get("power_default_w", {}).get("current")
                dm = by.get("power_max_w", {}).get("current")
                self.var_stock.set("原始功耗: 基础 %s W / 极限 %s W" % (fmt_num(db) if db is not None else "?", fmt_num(dm) if dm is not None else "?"))
                if db is not None and not self.var_base.get().strip():
                    try:
                        self.var_base.set(str(int(round(float(db)))))
                    except Exception:
                        pass
                if dm is not None and not self.var_max.get().strip():
                    try:
                        self.var_max.set(str(int(round(float(dm)))))
                    except Exception:
                        pass
                ov = by.get("nvvdd_ov_equation_max_mv", {}).get("current")
                if ov is None:
                    ov = by.get("nvvdd_rel_alt_follow_ov_mv", {}).get("current")
                if ov is not None:
                    try:
                        self.var_volt.set(fmt_num(float(ov)))
                    except Exception:
                        pass
                self._update_volt_info()
                self._log("[文件] %s" % p)
                self._log("[识别] 产品: %s | 架构: %s | SHA256: %s" % (prod, fam, _sha256_file(p)))
                self._update_preview()

            self._run_async(job, done)

        # ---------------- 预览 ----------------
        def _on_volt_toggle(self):
            try:
                self.ent_volt.config(state="normal" if self.var_volt_on.get() else "disabled")
            except Exception:
                pass
            self._update_preview()

        def _update_volt_info(self):
            by = {f.get("key"): f for f in self.fields}

            def cur(k, default="?"):
                f = by.get(k)
                v = f.get("current") if f else None
                return fmt_num(v) if v is not None else default

            ov = cur("nvvdd_ov_equation_max_mv")
            if ov == "?":
                ov = cur("nvvdd_rel_alt_follow_ov_mv")
            rel = cur("nvvdd_rel_fixed_mv")
            alt = cur("nvvdd_alt_fixed_mv")
            fam = (self.arch.get("family") or "").lower()
            lo, hi = FOLLOW_OV_RANGES.get(fam, (None, None))
            rng = "；跟随OV可设 %s–%s mV" % (fmt_num(lo), fmt_num(hi)) if lo is not None else ""
            self.var_volt_info.set("原始电压: REL %s / ALT %s / OV %s mV%s" % (rel, alt, ov, rng))

        def _update_preview(self):
            w = self.preview
            try:
                w.config(state="normal")
                w.delete("1.0", "end")
            except Exception:
                return
            if not self.fields:
                w.insert("end", "（先选择 BIOS 文件）")
                w.config(state="disabled")
                return
            try:
                base = int(self.var_base.get())
                maxw = int(self.var_max.get())
            except Exception:
                w.insert("end", "请输入整数功耗值")
                w.config(state="disabled")
                return
            if base <= 0 or maxw <= 0:
                w.insert("end", "功耗必须为正整数")
                w.config(state="disabled")
                return
            if maxw < base:
                w.insert("end", "⚠ 极限功耗必须 ≥ 基础功耗")
                w.config(state="disabled")
                return
            try:
                plan = build_plan(self.fields, base, maxw)
            except ToolErr as e:
                w.insert("end", "⚠ %s" % e)
                w.config(state="disabled")
                return
            by = {f.get("key"): f for f in self.fields}
            for k, v in plan.items():
                w.insert("end", "%-40s %10s  →  %s\n" % (k, fmt_num(by.get(k, {}).get("current")), fmt_num(v)))
            if self.var_volt_on.get():
                try:
                    vp = voltage_plan(self.fields, self.var_volt.get(), self.arch.get("family"))
                except ToolErr as e:
                    w.insert("end", "\n⚠ 电压上限: %s\n" % e)
                else:
                    w.insert("end", "\n" + "\n".join(vp["lines"]) + "\n")
            else:
                w.insert("end", "\n[电压上限] 不修改（保持原厂）\n")
            w.config(state="disabled")

        # ---------------- 输入校验 ----------------
        def _inputs_ok(self):
            if not self.source_path or not os.path.isfile(self.source_path):
                messagebox.showwarning(APP_TITLE, "请先选择有效的 BIOS 文件")
                return None
            if not self.fields:
                messagebox.showwarning(APP_TITLE, "尚未读取到 BIOS 字段，请等待读取完成")
                return None
            try:
                base = int(self.var_base.get())
                maxw = int(self.var_max.get())
            except Exception:
                messagebox.showwarning(APP_TITLE, "基础功耗和极限功耗必须为整数")
                return None
            if base <= 0 or maxw <= 0:
                messagebox.showwarning(APP_TITLE, "功耗必须为正整数")
                return None
            if maxw < base:
                messagebox.showwarning(APP_TITLE, "极限功耗必须 ≥ 基础功耗")
                return None
            volt = None
            if self.var_volt_on.get():
                try:
                    volt = parse_voltage(self.var_volt.get())
                except ToolErr as e:
                    messagebox.showwarning(APP_TITLE, str(e))
                    return None
            return base, maxw, volt

        # ---------------- 生成 ----------------
        def on_generate(self):
            v = self._inputs_ok()
            if not v:
                return
            base, maxw, volt = v
            src = self.source_path

            def job():
                return generate(src, base, maxw, volt)

            def done(kind, val):
                if kind == "err":
                    self._log("[失败] %s" % val)
                    messagebox.showerror(
                        APP_TITLE,
                        "生成失败:\n%s\n\n提示：若 ROM 属于 GTX 10 系 (Pascal)，当前底层 nvbios 不支持该架构；也可能数值超出该 ROM 字段可编码范围。" % (val,))
                    return
                self.last_result = val
                for line in val.get("log", []):
                    self._log(line)
                vtxt = ("电压上限: %s mV（%s）" % (fmt_num(val.get("voltage_mv")), val.get("voltage_mode"))) if val.get("voltage_mv") is not None else "电压上限: 不修改"
                messagebox.showinfo(APP_TITLE, "生成成功!\n\n%s\nROM: %s\npayload: %s\n\n输出目录: %s" % (vtxt, val["rom"], val["payload"], os.path.dirname(val["rom"])))

            self._run_async(job, done)

        # ---------------- 刷入 ----------------
        def on_flash(self):
            v = self._inputs_ok()
            if not v:
                return
            base, maxw, volt = v
            gpu = self._selected_gpu()
            if gpu is None:
                messagebox.showwarning(APP_TITLE, "未检测到可用的 NVIDIA GPU（请点击\"刷新 GPU 列表\"）")
                return
            if not is_admin():
                if messagebox.askyesno(APP_TITLE, "刷入需要管理员权限。\n\n是否以管理员身份重新启动本程序？"):
                    if _elevate():
                        self.destroy()
                    else:
                        messagebox.showerror(APP_TITLE, "提权失败")
                return
            gpu_name = "%s: %s [%s @ %s]" % (gpu.get("index"), gpu.get("name"), gpu.get("pci_id", "?"), gpu.get("location", "?"))
            vtxt = "不修改"
            if volt is not None:
                try:
                    vp = voltage_plan(self.fields, volt, self.arch.get("family"))
                    vtxt = "%s mV（%s%s）" % (
                        fmt_num(volt), vp["mode"],
                        "，启用 follow_ov 不可逆" if vp.get("switch_needed") else "")
                except ToolErr:
                    vtxt = "%s mV" % fmt_num(volt)
            ok = messagebox.askokcancel(
                "确认刷入",
                "目标 GPU: %s\n\n将生成 基础 %d W / 极限 %d W、电压上限 %s 的修改版 payload，并通过 vbios-loader 写入驱动注册表 override。\n\n⚠ 写入后需要重启 Windows 才会生效；修改版 VBIOS 未经签名，风险自负。\n\n确认继续？" % (gpu_name, base, maxw, vtxt),
                icon="warning",
            )
            if not ok:
                return
            src = self.source_path
            idx = gpu.get("index", 0)

            def job():
                res = generate(src, base, maxw, volt)
                rc, out, err = run_tool(LOADER, ["load", res["payload"], "--gpu", str(idx), "--json"])
                j = parse_json(out)
                if rc != 0 or not isinstance(j, dict) or j.get("ok") is False:
                    raise ToolErr("vbios-loader load 失败: " + error_text(out, err, rc))
                load_msg = out.strip()
                rc2, out2, err2 = run_tool(LOADER, ["verify", "--gpu", str(idx), "--json"])
                verify_msg = out2.strip() or err2.strip()
                return res, load_msg, verify_msg

            def done(kind, val):
                if kind == "err":
                    self._log("[失败] %s" % val)
                    messagebox.showerror(APP_TITLE, "刷入失败:\n%s" % val)
                    return
                res, load_msg, verify_msg = val
                self.last_result = res
                for line in res.get("log", []):
                    self._log(line)
                self._log("[load] " + load_msg)
                self._log("[verify] " + verify_msg)
                if messagebox.askyesno(APP_TITLE, "override 已写入!\n\n重启 Windows 后生效。\n\n是否立即重启？"):
                    try:
                        subprocess.Popen(["shutdown", "/r", "/t", "5"])
                        self._log("[重启] 已计划 5 秒后重启")
                    except Exception as e:
                        messagebox.showerror(APP_TITLE, "重启命令失败: %s" % e)

            self._run_async(job, done)

        def on_unload(self):
            gpu = self._selected_gpu()
            if gpu is None:
                messagebox.showwarning(APP_TITLE, "未检测到可用的 NVIDIA GPU")
                return
            if not is_admin():
                if messagebox.askyesno(APP_TITLE, "需要管理员权限。\n\n是否以管理员身份重新启动本程序？"):
                    if _elevate():
                        self.destroy()
                return
            idx = gpu.get("index", 0)
            if not messagebox.askokcancel("确认卸载", "将移除 GPU %s 的 VBIOS override 并恢复之前的固件设置。\n\n重启 Windows 后生效。确认继续？" % idx, icon="warning"):
                return

            def job():
                rc, out, err = run_tool(LOADER, ["unload", "--gpu", str(idx), "--json"])
                j = parse_json(out)
                if rc != 0 or not isinstance(j, dict) or j.get("ok") is False:
                    raise ToolErr("vbios-loader unload 失败: " + error_text(out, err, rc))
                return out.strip()

            def done(kind, val):
                if kind == "err":
                    self._log("[失败] %s" % val)
                    messagebox.showerror(APP_TITLE, "卸载失败:\n%s" % val)
                    return
                self._log("[unload] " + val)
                if messagebox.askyesno(APP_TITLE, "已移除 override，重启 Windows 后生效。\n\n是否立即重启？"):
                    try:
                        subprocess.Popen(["shutdown", "/r", "/t", "5"])
                        self._log("[重启] 已计划 5 秒后重启")
                    except Exception as e:
                        messagebox.showerror(APP_TITLE, "重启命令失败: %s" % e)

            self._run_async(job, done)

        def on_open_out(self):
            if not self.source_path:
                messagebox.showwarning(APP_TITLE, "请先选择 BIOS 文件")
                return
            d = Path(self.source_path).parent / "output"
            d.mkdir(parents=True, exist_ok=True)
            try:
                os.startfile(str(d))
            except Exception as e:
                messagebox.showerror(APP_TITLE, "无法打开目录: %s" % e)

        def on_elevate(self):
            if is_admin():
                messagebox.showinfo(APP_TITLE, "当前已是管理员权限")
                return
            if _elevate():
                self.destroy()
            else:
                messagebox.showerror(APP_TITLE, "提权失败（用户取消了 UAC？）")

    try:
        ctypes.windll.shcore.SetProcessDpiAwareness(1)
    except Exception:
        pass
    app = App()
    if not app.ask_disclaimer():
        app.destroy()
        return
    app.after(300, app.refresh_gpus)
    app.mainloop()


def main():
    # 每次启动均要求管理员权限：打包后的 exe 由 manifest (requireAdministrator) 触发 UAC；
    # 直接以 Python 源码运行时在此触发 UAC 提权重启。
    if "--selftest" not in sys.argv and not is_admin() and "--elevated" not in sys.argv:
        if _elevate():
            return
    if "--selftest" in sys.argv:
        i = sys.argv.index("--selftest")
        args = sys.argv[i + 1:i + 6]
        if len(args) < 4:
            sys.exit(2)
        volt = args[4] if len(args) >= 5 and args[4].strip() not in ("", "-") else None
        ok = selftest(args[0], args[1], args[2], args[3], volt)
        sys.exit(0 if ok else 1)
    main_gui()


if __name__ == "__main__":
    main()
