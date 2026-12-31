# NVBiosPowerTool

NVIDIA 显卡 VBIOS **功耗 / 供电 / 电压上限** 中文图形界面工具。

***目前仅在CMP 30HX(TU116) RTX 2080Ti（TU102) RTX 4070 Ti SUPER(AD103)上进行测试 

如有显卡不兼容或者其他情况请在issue向我反馈 反馈格式 系统版本+显卡品牌/型号/核心+驱动版本 

如WINDOWS11 25H2+索泰X-GAMING RTX 4070 Ti SUPER(AD103)+610.52

目前没有笔记本进行测试 我从来没折腾过笔记本 由于涉及到EC之类的复杂内容 虽然不是刷VBIOS但是也要慎用

它把两个开源命令行工具包装成一个 Windows 单文件 EXE，让你不用记命令就能：

- 读取显卡 VBIOS 的功耗上限、供电接口功率 / 电流、电压上限等字段
- 自动按比例缩放供电表（默认功耗、最大功耗、供电接口额定值、OCP 门限等）
- 修改 NVVDD 核心电压上限（V/F 或 REL/ALT follow-OV）
- 一键生成修改后的 ROM + 加载器 payload，并校验
- 通过 `vbios-loader` 加载 / 卸载覆盖（重启后自动恢复原厂 BIOS）

> ⚠️ **免责声明**
> 修改显卡 BIOS/固件（包括功耗上限、供电门限、电压上限）有**变砖、花屏、黑屏、供电/核心损坏**风险。
> 本工具按“现状”提供，不附带任何担保。请先备份原厂 VBIOS，并自行承担全部风险。
> 仅建议在确认散热、供电、驱动与备份都到位后使用。不要用于违反所在地区法律或 NVIDIA 许可的用途。

## 界面与版本

- 当前版本：**v1.1.2**
- 简体中文 Tkinter GUI，单文件 EXE
- 每次启动请求管理员权限（manifest `requireAdministrator`）
- 首次启动显示免责声明，确认一次后本机不再重复弹出
- 支持 GPU 选择、ROM 校验、字段编辑、payload 生成、加载/卸载、`status` 查询

## 支持范围

底层字段解析依赖 `nvbios` 0.1.48（`Panchovix/nvidia-vbios-vix-editor`），覆盖的 VBIOS 家族以该上游为准：

- **Turing**（GTX 16 / RTX 20 系，如 RTX 2080 Ti）
- **Ampere**（RTX 30 系）
- **Ada Lovelace**（RTX 40 系）
- **Blackwell**（RTX 50 系，取决于上游当前版本）
- **GTX 10 系（Pascal）不支持**：会给出明确提示

> 生成 ROM / payload 不代表所有显卡都能稳定加载。上游 `vbios-loader` 对 Turing / Ampere / Ada / Blackwell 的支持带有实验性质；不同驱动版本、Secure Boot、反作弊软件可能导致加载失败或冲突。

## 使用步骤

1. 先备份原厂 VBIOS（GPU-Z 导出或厂商工具），并保存到安全位置。
2. 运行 `NVBiosPowerTool.exe`（会请求 UAC 管理员权限）。
3. 首次启动会弹出免责声明；确认后本机只需确认一次。
4. 选择你的原厂 `.rom` 文件。
5. 在界面中修改：
   - 默认功耗（W）
   - 最大功耗（W）
   - 供电接口额定值 / OCP 门限（按比例生效，保持“最大 ≥ 默认”）
   - 电压上限（mV，可选 follow-OV）
6. 点击生成，检查输出目录中的：
   - `*.rom`（修改后的 ROM）
   - `*.payload.bin`（给 `vbios-loader` 的 payload）
   - `*_original.bak.rom`（原厂备份）
   - `*_report.json`（修改报告）
7. 确认无误后点击加载，等待成功提示；重启后生效。
8. 如需恢复：点击卸载并重启，或再次运行原厂 ROM / 加载器恢复。

## 从源码构建

环境要求：Windows 10/11 x64、Python 3.9+、PyInstaller 6.x。

```powershell
cd NVBiosPowerTool-GitHub
python -m pip install pyinstaller
powershell -ExecutionPolicy Bypass -File .\build.ps1
```

构建产物：`dist\NVBiosPowerTool.exe`。

目录结构：

```text
NVBiosPowerTool-GitHub/
├─ NVBiosPowerTool.py               # 中文 GUI 源码
├─ NVBiosPowerTool.spec             # PyInstaller 相对路径 spec
├─ build.ps1                        # 一键构建脚本
├─ README.md
├─ LICENSE                          # GPL-3.0-or-later
├─ THIRD_PARTY_NOTICES.md
└─ third_party/
   ├─ bin/
   │  ├─ nvbios.exe                 # 上游开源工具
   │  └─ vbios-loader.exe           # 上游开源工具
   ├─ nvbios-src.zip                # nvbios 0.1.48 对应源码（解压即得源码目录）
   └─ vbios-loader-src.zip          # vbios-loader v0.5.0 对应源码（解压即得源码目录）
```

> EXE 发布建议放在 GitHub 的 **Releases** 页面，不要提交 `dist/`、`build_tmp/` 或任何测试 ROM 到仓库。

## 第三方组件与许可证

本项目以 **GPL-3.0-or-later** 发布，并内嵌以下第三方开源组件（均为 GPL-3.0-or-later）：

| 组件 | 版本 | 来源 | 说明 |
|---|---|---|---|
| `nvbios` | 0.1.48 | https://github.com/Panchovix/nvidia-vbios-vix-editor | 读取 / 修改 / 校验 VBIOS 字段并生成 payload |
| `vbios-loader` | v0.5.0 | https://github.com/Panchovix/nvidia-windows-vbios-vix-loader | Windows 下加载 VBIOS 覆盖（payload） |

对应源码已打包在 `third_party/nvbios-src.zip` 与 `third_party/vbios-loader-src.zip` 中（解压即得完整源码目录），许可证原文见各自压缩包内的 `LICENSE` / `THIRD_PARTY_NOTICES.md`。本仓库的 GUI、字段缩放逻辑与打包脚本为本项目自写，但**整体不是 100% 自研**；任何再分发都必须遵守 GPL-3.0-or-later 的规定（保留版权声明、提供对应源码、不得附加额外限制）。

## 常见问题

- **为什么每次启动都弹 UAC？** 因为工具需要管理员权限操作驱动 / 加载器。若从已提权终端启动，Windows 不会再弹 UAC。
- **加载失败怎么办？** 确认 ROM 与原卡型号匹配、Secure Boot / 反作弊未拦截；可先用原厂 ROM 恢复。
- **能改显存容量或解锁 SM 吗？** 不能。本工具只改 VBIOS 中的功耗 / 供电 / 电压配置，显存容量与 SM 数量由硬件 / 熔丝决定。
- **支持 GTX 10 系吗？** 不支持（`nvbios` 不覆盖 Pascal）。

## 致谢

- [Panchovix/nvidia-vbios-vix-editor](https://github.com/Panchovix/nvidia-vbios-vix-editor)
- [Panchovix/nvidia-windows-vbios-vix-loader](https://github.com/Panchovix/nvidia-windows-vbios-vix-loader)
