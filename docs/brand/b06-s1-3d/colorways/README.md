# B06-S1 · 3D Logo Colorways

在最终版 **B06-S1 3D 矢量 logo**（对角切角 + 居中）基础上做的 6 套配色。**01 保留原版橙 × 蓝**；02—06 全部取自 `virtual-path-ai-fab/frontend/src/styles.css` 的 ai-fab brand book 与 UI tokens，适配软件浅色 / 深色界面。

总览：`00-colorways-board.png` / `@2x.png`（每张卡用方案 A 正面斜切厚板展示，背景为该配色的推荐界面底色）

## 配色一览

| 编号 | 目录 | 定位 | 主体（板正面 / 顶面 / 侧面） | 窗口 | F | 折臂 | 适配界面 |
| --- | --- | --- | --- | --- | --- | --- | --- |
| **01** | `01-orange-blue` | 原版参考 | `#FF8A2A→#FF5214` / `#FFB35E→#FF9838` / `#E85618→#B2370A` | `#050505` | `#FFFFFF→#EEF3FB` | `#5F90FF→#2253F5` | 深色底（原参考图） |
| **02** | `02-path-blue` | 软件蓝 · 浅色 UI | `#4AA6E0→#1F6FB2` / `#A9DFF8→#54A9DC` / `#175585→#0B2843` | `#06131F` | 白 `#EDF5FC` | Ice→Steel `#8ED8F6→#2F86C4` | Porcelain/Mist 浅色界面 |
| **03** | `03-deep-ink` | 软件蓝 · 深色 UI | `#3B8FCB→#174E80` / `#8FD4F3→#3E97D6` / `#123B5C→#071A2F` | `#020A12` | 白 `#EEF6FD` | Sky→Ice `#A5E7FA→#54A9DC` | Deep Ink 深色界面 |
| **04** | `04-graphite` | 中性石墨 · 浅色 UI | `#7C8FA4→#2F4257` / `#B9C8D8→#7E93A9` / `#223346→#0F1B28` | `#071A2F` | 白 `#EEF4FA` | Sky→Path Blue `#5FB4E4→#1F6FB2` | 浅色界面 / 中性场景 |
| **05** | `05-violet` | 紫罗兰 · 深色 UI | `#8A87EB→#3D3B84` / `#C2C0FA→#8A87EB` / `#2E2C63→#1B1A3D` | `#07081A` | 白 `#F1F1FF` | Ice→Steel `#8ED8F6→#2F86C4` | 深色界面 / 强调模块 |
| **06** | `06-emerald` | 翡翠绿 · 浅色 UI | `#22AC80→#0C7354` / `#7CE0BD→#2BB98C` / `#07523C→#043828` | `#04140F` | 白 `#EFF9F4` | Sky→Path Blue `#6FC2EE→#1F6FB2` | 浅色界面 / 成功态场景 |

### 对应软件 tokens（`frontend/src/styles.css`）

- Deep Ink `#06131F` · Ink `#071A2F` · Navy `#0B2843` · Navy Light `#123B5C`
- Path Blue `#1F6FB2` · Steel `#2F86C4` · Sky `#54A9DC` · Ice `#67BBE9`
- Silver `#DCE6EF` · Mist `#EDF3F8` · Porcelain `#F4F7FA` · White `#FFFFFF`
- 语义色：`--ok #0C7354`（06 Emerald）· `--violet-ink #3D3B84`（05 Violet）
- 页面渐变参考：`--page-base: linear-gradient(160deg, #F4F7FA 0%, #E3EDF5 46%, #D4E4F0 100%)`、dark `--bg #06131F`

> 03 Deep Ink 的板正面/侧面比 02 Path Blue 更深一档，保证在 `#06131F` 深色底上仍有清晰的三维面层次；04/05/06 的明暗面由对应 tokens 派生（同色系提亮 / 压暗）。

## 文件结构

```text
colorways/
 00-colorways-board.png / @2x.png   六套配色总览板
 01-orange-blue/                    a-oblique · b-dimetric-14 · c-dimetric-24（各 .svg + .png）
 02-path-blue/
 03-deep-ink/
 04-graphite/
 05-violet/
 06-emerald/
 source-b06-colorways.mjs           生成脚本（改色只需改 palettes 数组）
```

每个配色目录内：

- `a-oblique.svg/.png` — 方案 A 正面斜切厚板（最接近原平面 logo）
- `b-dimetric-14.svg/.png` — 方案 B 14° 微轴测（推荐主用）
- `c-dimetric-24.svg/.png` — 方案 C 24° 深轴测
- SVG 为 512 × 512 透明底矢量；PNG 为 1024 × 1024 透明底，实测 alpha 包围盒中心均为 (511, 511)，所有切角、留白与中心位置与原版完全一致。

## 使用建议

- **软件浅色界面**：主推 `02-path-blue`，备选 `04-graphite`（中性）/ `06-emerald`（成功/环保主题）。
- **软件深色界面**：主推 `03-deep-ink`，备选 `05-violet`。
- **营销 / 参考稿**：保留 `01-orange-blue` 作为原始对照。
- 透明 PNG 请按对应界面底色放置：02/04/06 放在 Mist/白底，03/05 放在 Deep Ink/深色底；若需要其他尺寸，直接从 SVG 导出即可。
