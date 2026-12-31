# Third-Party Notices

NVBiosPowerTool（本项目的 GUI 源码、打包脚本与中文界面）以 **GPL-3.0-or-later** 发布。

本项目内嵌或再分发以下第三方开源组件。各组件版权归其原作者所有，均按 **GPL-3.0-or-later** 授权。

## 1. nvbios 0.1.48

- 项目：`Panchovix/nvidia-vbios-vix-editor`
- 仓库：https://github.com/Panchovix/nvidia-vbios-vix-editor
- 对应源码：`third_party/nvbios-src.zip`（本地导入时提交 `c95e137`，版本 0.1.48；解压即得源码目录）
- 二进制：`third_party/bin/nvbios.exe`（未修改）
- 许可证：GPL-3.0-or-later；见压缩包内 `LICENSE`
- 其他第三方声明：见压缩包内 `THIRD_PARTY_NOTICES.md` 与 `NOTICE.md`

`nvbios` 用于解析 VBIOS、修改功耗 / 供电 / 电压字段、校验 ROM 并生成加载器 payload。

## 2. vbios-loader v0.5.0

- 项目：`Panchovix/nvidia-windows-vbios-vix-loader`
- 仓库：https://github.com/Panchovix/nvidia-windows-vbios-vix-loader
- 对应源码：`third_party/vbios-loader-src.zip`（v0.5.0 标签源码归档；解压即得源码目录）
- 二进制：`third_party/bin/vbios-loader.exe`（未修改）
- 许可证：GPL-3.0-or-later；见压缩包内 `LICENSE`
- 其他第三方声明：见压缩包内 `THIRD_PARTY_NOTICES.md`

`vbios-loader` 用于在 Windows 下加载 / 卸载 VBIOS 覆盖 payload。

## 3. 本项目的改动

- `NVBiosPowerTool.py`：中文 Tkinter GUI、字段比例缩放、电压上限编辑、生成 / 加载流程封装
- `NVBiosPowerTool.spec`：PyInstaller 打包配置（相对路径）
- `build.ps1`：构建脚本

除上述自写部分外，本项目不声称对 `nvbios`、`vbios-loader` 或其中第三方代码拥有版权。

## 4. 无担保

本软件按“现状”提供，不附带任何明示或暗示的担保，包括但不限于适销性、特定用途适用性及不侵权担保。修改显卡固件可能导致硬件损坏或数据丢失，风险由使用者自行承担。

## 5. GPL 合规提示

再分发本项目的 EXE 或源码时，请：

1. 保留本文件、`LICENSE` 及第三方组件中的版权与许可证声明；
2. 提供对应源码（本仓库 `third_party/` 已包含）；
3. 不对 GPL-3.0-or-later 授予的权利附加额外限制。
