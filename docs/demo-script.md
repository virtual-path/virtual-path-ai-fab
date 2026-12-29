# 3 分钟现场演示脚本（Virtual Path AI-Fab）

> 赛事：Hackbridge × neXus AI Hackathon 2027 · 赛道 `05 AI × Business · 产业落地`
> 形式：线上初赛录屏 / 现场路演（3:00，超时扣分请严格卡表）
> 演示提示词：`方形法兰盘，中心孔30mm，四角4个M8安装孔`
> 收尾金句：**“AI 生成的不只是模型，而是一条能跑的生产路径。”**

---

## 0. 演示前准备清单（Pre-flight）

### 0.1 环境（提前 30 分钟完成，按顺序）

| 步骤 | 命令 / 检查 | 期望结果 |
|---|---|---|
| 1. 环境文件 | 仓库根目录 `Copy-Item .env.example .env`；离线演示保持 `LLM_MODE=cache`（或留空 `LLM_*` 让 `auto` 自动走缓存）；在线演示填 `LLM_BASE_URL` / `LLM_API_KEY` / `LLM_MODEL`，`LLM_MODE=auto` 或 `live` | `.env` 不入库；密钥不回显 |
| 2. 启动仿真服务 | 同级目录已构建的 jar：`java -jar ..\virtual-path-sim\target\virtual-path-sim-0.1.0-SNAPSHOT.jar`（端口 8090）；或（Docker 可用时）`docker compose up -d --build sim` | `http://localhost:8090/api/v1/health` 返回 `status: UP` |
| 3. 启动后端 | `cd backend`；`.venv\Scripts\python -m uvicorn app.main:app --port 8000` | `http://localhost:8000/api/health` 返回 `status: ok`，`sim_url` 指向 `http://localhost:8090` |
| 4. 启动前端 | `cd frontend`；`npm run dev`（http://localhost:5173） | 页面可打开，`/api` 与 `/files` 代理正常（若用 Docker：`docker compose up --build` 后访问 http://localhost:8080） |
| 5. 预热 | 用演示提示词完整跑一遍“生成 → 工艺 → 仿真（10 件，seed 42）→ 回放 → 报告” | 3D 视口出现法兰盘与尺寸；步骤 4 个；KPI 与时间轴出现；报告可打开 |
| 6. 正式演示准备 | 刷新页面（或保留预热好的任务用于“重放报告”） | 浏览器缩放 100%–125%，全屏，关闭通知与无关标签页 |

### 0.2 预期数字（预热时核对；真实前端 + 后端 + sim 联调实测，2026-12-27）

| 指标 | 实测值（法兰盘链、10 件、seed 42、warmup 0、S4 scrapRate 0.08） |
|---|---|
| 工位 / 工步 | S1 铣平面 → S2 钻孔 → S3 去毛刺 → S4 视觉检测（5 个孔） |
| 良品 / 报废 | 8 / 2（2 件均在 S4 被检出，NG 率 20%） |
| 节拍（Takt） | 86.7 s |
| 瓶颈 / 最高利用率 | S1 / 14.3%（OEE 13.9%） |
| 平均交付周期 / P95 | 444.6 s / 767.3 s |
| NG 检出事件 | job_4 @ 335.94 s、job_8 @ 632.33 s，均在 S4 |
| 事件数 / 时间轴范围 | 167 条 / 0–769.9 s（job.arrive 10、job.start 40、job.finish 40、machine.state 75、order.done 1、shift.change 1） |
| 判定 | NG 率 20% > 阈值 15% → **有条件可行（CONDITIONAL）** |

> 说明：`scenarioId` 由工步链哈希派生（`scn_aifab_645e0401ac`），而 sim 的确定性随机流以 `scenarioId` 为键，因此同一工步链 + seed 42 每次演示都得到同样的 8 良品 / 2 NG、同样的 KPI 与 NG 时刻（换任务编号也一样；horizon 固定 4800 s）。若改用其他提示词（如支架或轴套）或改动工件数量，数字会相应变化；`docs/feasibility.md` 里 507.11 s / 7200 s 的早期探针使用过另一个 scenarioId，仅作可行性证据。

### 0.3 备用物料（放在第二个窗口/桌面）

- 录屏备份视频（完整 3 分钟流程，离线可播）
- 关键截图：3D 零件 + 参数、工艺步骤、KPI 卡片、回放中 S4 变红画面、可行性报告
- 打印版/PDF 报告（`GET /api/report/{task_id}?format=html` 浏览器打印）
- 一张纸：本脚本时间点 + 收尾金句

---

## 1. 逐镜脚本（0:00 – 3:00）

| 时间 | 画面 / 屏幕 | 动作 | 口播（逐字稿，可按语速微调） |
|---|---|---|---|
| **0:00–0:15** | 首页全景：标题 “Virtual Path AI-Fab”、提示词输入框 | 面向镜头，手离开键盘 | “一句话就能把零件变成一条能跑的生产线。我们是 Virtual Path AI-Fab：输入自然语言，系统生成 CAD、工艺、仿真回放，最后给出可行性结论。” |
| **0:15–0:35** | 底部输入框 + 3D 视口 AI 建模动画 + 右侧「对话」实时进度 | 粘贴/输入 `方形法兰盘，中心孔30mm，四角4个M8安装孔`，点击「一键演示」或「生成模型」；等待时指向视口动画与右侧对话 | “比如这句中文：方形法兰盘，中心孔 30 毫米，四角 4 个 M8 安装孔。等待不无聊——3D 视口在播 AI 建模动画，右侧对话页实时显示 AI 的每一步：理解需求、大模型流式写出 build123d 脚本、静态白名单检查、沙箱执行导出。模型接口任意 OpenAI 兼容端点，密钥由用户自己填；失败时把报错回喂给模型自动重试，最多 3 次；没有密钥或全部失败时，用离线缓存脚本兜底。” |
| **0:35–0:55** | 3D 视口（STL 零件、X/Y/Z 尺寸、网格）+ 对话里的建模结果卡片 | 鼠标拖动旋转零件；展开对话结果卡片里的「查看 build123d 脚本」 | “看，120 乘 120 乘 12 的方形法兰盘：中心孔 30 毫米，四角 4 个 M8 安装孔，一共 5 个孔。右侧对话里是这次生成的完整记录：模型、耗时、三角面、包围盒、参数和 build123d 脚本。这段代码不会无沙箱执行：先过 AST 白名单，再进隔离子进程，有运行时审计钩子和 30 秒超时，容器里后端还是非 root 用户。” |
| **0:55–1:15** | 工艺规划面板：4 个工步卡片与规则列表 | 点击「生成工序」；指针依次点过 S1–S4 | “接下来是工艺规划：规则和模板优先，不依赖大模型——毛坯铣平面 S1，5 个孔钻孔 S2，去毛刺 S3，最后视觉检测 S4。检测工位是唯一产生 NG 的地方，由仿真的报废率驱动，默认 8%。” |
| **1:15–1:45** | 对话里的「仿真推演完成」卡片 → KPI 标签页 | 一键演示自动继续；指针指向对话卡片里的节拍 / NG 率 / 瓶颈与「真实 sim」徽标，再点右侧 KPI 标签页 | “把工步映射成标准 Scenario，调用我们固定提交构建的离散事件仿真引擎 virtual-path-sim。10 件、随机种子 42：良品 8 件，报废 2 件，NG 率 20%；瓶颈在 S1，节拍约 87 秒，平均交付周期约 445 秒。如果仿真服务不可达，会自动切换到确定性本地回退，并明确打上回退徽标，不会悄悄造数。” |
| **1:45–2:25** | 3D 产线回放：四个工位、工件、机台灯、时间轴 | 点播放；等工件流到 S4 出现红色 NG；暂停后把时间轴往回拖再拖回 | “这是由事件轨迹驱动的产线回放：工件从 S1 流入，机台灯随加工状态变色，到 S4 视觉检测触发，被判 NG 的工件变红并停在检测工位——两件报废就是这里来的。时间轴可以来回拖，每一步都和仿真事件一一对应。” |
| **2:25–2:50** | 可行性报告抽屉：判定徽标、KPI、findings、suggestions、NG 事件 | 点击「生成报告」；滚动报告；点开可打印 HTML | “最后是可行性报告。NG 率 20% 超过 15% 的阈值，所以结论是‘有条件可行’，而不是粉饰成‘可行’。报告同时指出瓶颈 S1、两件 NG 的检出时刻，并给出建议：降低检测报废率、复核钻孔质量、平衡 S1 节拍。报告可以一键打印。” |
| **2:50–3:00** | 回到主界面或停留在报告判定处 | 面向评委，放慢语速 | “从一句话，到模型、工艺、仿真、回放和可行性结论——**AI 生成的不只是模型，而是一条能跑的生产路径。** 谢谢。” |

**时间不够时的删减顺序：** 先压缩 0:35–0:55（不逐行看脚本，只指 `PARAMS` 和 `source`），再压缩 0:55–1:15（一句话带过 4 个工位）。**不要删** 1:45–2:25 的回放和 2:50–3:00 的收尾金句。

---

## 2. 备用切换方案（Fallback switches）

| 现场情况 | 触发 / 操作 | 观众看到什么 | 口播话术 |
|---|---|---|---|
| **没有 LLM 密钥** | 无需操作：`LLM_MODE=auto` 且未配置时自动用缓存；或提前设 `LLM_MODE=cache` | `source: fallback`，尝试记录只有一条 `source: fallback`，`model: null` | “离线也能完整演示：这是预置的 build123d 缓存脚本，走的是同一套沙箱。” |
| **LLM 超时 / 报错 / 生成脚本跑不通** | 自动：失败后把错误回喂，最多重试 3 次，仍失败则回退缓存 | `attempts` 里能看到每次失败原因，最终 `source: fallback` | “大模型不是每次都一次成功，系统会带着报错重试，失败也有兜底，演示不中断。” |
| **仿真服务没起来** | 自动：`POST /api/simulate` 检测到不可达/异常后用本地确定性回退 | `meta.source = local-fallback`，界面出现回退徽标，报告多一条说明和建议 | “仿真服务不可达时用确定性的本地回退，事件格式完全一致、并明确标注；正式 KPI 以 virtual-path-sim 为准。” |
| **现场断网** | 提前用 `LLM_MODE=cache` + 本地 jar 运行 sim | 全流程正常（sim 是本机 Java 进程，不需要外网） | “整个演示可以完全离线运行，结果可复现。” |
| **后端进程异常退出** | 重启 `.venv\Scripts\python -m uvicorn app.main:app --port 8000`；任务与尝试记录都在 SQLite 里，重新打开 `GET /api/report/{task_id}` 即可 | 页面刷新后恢复 | “数据都落盘在本地 SQLite，重启不丢任务。” |
| **前端白屏 / 浏览器异常** | 刷新页面；或直接打开 `http://localhost:8000/api/report/{task_id}?format=html` 展示报告；仍不行切录屏 | 报告页或备份视频 | “直接看服务端生成的可打印报告。” |
| **时间超了 / 现场紧张** | 跳过脚本细看与工艺细节，保 KPI、回放、结论、金句；预热也可用「一键演示」按钮一次跑完 生成模型 → 生成工序 → 运行仿真 → 生成报告（4 个阶段） | 四阶段自动依次完成并提示“一键演示完成” | 按 1:15 之后继续 |
| **判定显示“可行”** | 正常展示 | `verdict: FEASIBLE · 可行` | “NG 率不超过 15% 且产出过半，判定可行，并给出瓶颈与改进建议。” |
| **演示中途需要重来** | 重新输入提示词生成（会新建任务）；或对已有任务重跑仿真 | 新任务/新结果 | “每次生成都会创建新任务，旧任务报告仍可追溯。” |

---

## 3. 问答要点（Q&A talking points）

**Q1：这和市面上的 Text-to-CAD 有什么区别？**
A：Text-to-CAD 到几何就结束了。我们在几何之后继续走完工艺规划、离散事件仿真、3D 产线回放和可行性判定，把“模型”变成“能跑、能验证、能解释的生产路径”。而且几何生成过程是可审计的：每次尝试的脚本和报错都记录在 SQLite 的 `attempts` 表里。

**Q2：`virtual-path-sim` 是什么时候写的？是不是赛前就有？**（诚实披露）
A：是同一团队的作品，属于 Virtual Path 套件的既有基础设施。**它的仓库创建于 2026-12-25/26，晚于 11 月 29 日的初赛开始时间**；套件里其他仓库在初赛期间也有提交，我们不会说“全部在赛前就开源了”。本次竞赛的全部新增代码都在新仓库 `virtual-path-ai-fab` 里，没有修改任何旧仓库；对 sim 的复用只是通过固定 commit `1c2e14f` 的 HTTP API，并由新仓库里的 Dockerfile 从源码构建。完整时间线、commit 和许可证见 `docs/prior-art.md`。

**Q3：LLM 生成的 Python 代码直接执行，不怕吗？**
A：它从不无沙箱执行。共五层：静态 AST 白名单（只允许 `build123d` 和 `math`，禁 dunder、`open`、`eval`、`exec`、`__import__` 等，脚本上限 20 KB）→ `python -I` 隔离子进程（最小环境、不含密钥、独立临时目录、30 秒超时）→ 运行时审计钩子（拦截子进程、网络和越界写文件）→ 受限 builtins 与导入白名单 → 容器内非 root 用户。诚实地说，这是面向演示的纵深防御，不是面向恶意多租户的强沙箱；公网部署需要 microVM/gVisor 级别的隔离。

**Q4：NG 是怎么来的？集成了视觉检测吗？**
A：没有集成 `virtual-path-vision`——它是 Windows WPF/.NET 应用，不在 Linux 容器路径里。NG 只来自仿真里 S4 检测工位的 `scrapRate`（默认 0.08），`job.finish` 事件带 `scrapped=true` 时回放变红、报告计入 NG 率。

**Q5：没有大模型密钥还能演示吗？**
A：能。`LLM_MODE=auto` 且未配置密钥时自动使用缓存脚本；也可以显式 `LLM_MODE=cache`。密钥只存在本地 SQLite 或环境变量里，API 只返回 `has_api_key` 和 `****abcd` 提示，从不回显明文；`.env` 已被 git 忽略。

**Q6：为什么结论是“有条件可行”？**
A：判定规则是：有仿真结果、NG 率 ≤ 15%、良品数 ≥ 工件数的一半，才判“可行”。探针数据 10 件里报废 2 件，NG 率 20%，超过阈值，所以是“有条件可行”，并给出针对性建议。系统不粉饰结果，这正是可行性分析的意义。

**Q7：为什么选 build123d？**
A：Python 原生的 CAD-as-code，基于 OpenCascade，能直接导出 STL 和 STEP，并且我们可以要求模型输出一个字面量 `PARAMS` 字典，把几何参数一路传到工艺规划，不依赖解析网格。版本固定在 `backend/requirements.txt`（编写环境为 build123d 0.15.0，要求 Python ≥ 3.12）。

**Q8：仿真结果可信吗？和 sim 不可达时的回退有什么区别？**
A：仿真走真实 DES 内核 `virtual-path-sim`（固定提交、同步运行、seed 可复现），`meta.source = sim`，报告称其为权威结果；不可达时用确定性本地回退，`meta.source = local-fallback`，`run_id` 为空，报告明确写“KPI 仅作示意”。前端也会显示回退徽标。

**Q9：Docker 部署验证过吗？**
A：诚实地讲：编写环境里 Docker 守护进程没有运行，所以 `docker-compose.yml` 和三个 Dockerfile 是编写完成但**未在编写环境构建/运行验证**的；我们验证的是本地开发路径，并已在文档里明确标注。在装有 Docker 的机器上执行 `docker compose up --build` 即可验证。

**Q10：范围边界是什么？**
A：单零件、单工艺链、单产线 4 个工位（S1–S4）。不是完整 MES，不做真实 PLC 握手，不做多零件装配，不做国产 GPU 适配，不做 CAM 刀路。更远的 Stage B–D 规划写在 `docs/architecture.md` 第 14 节。

---

## 4. 附：30 秒自检命令（PowerShell）

```powershell
Invoke-RestMethod http://localhost:8090/api/v1/health                  # status = UP（sim）
Invoke-RestMethod http://localhost:8000/api/health                      # status = ok，llm.configured = False/True
Invoke-RestMethod http://localhost:8000/api/settings/llm                # 确认 mode / configured / source，无明文 key
Invoke-RestMethod -Method Post -Uri http://localhost:8000/api/generate -ContentType 'application/json; charset=utf-8' -Body '{"prompt":"方形法兰盘，中心孔30mm，四角4个M8安装孔"}'
# 记下返回的 task_id，再依次 POST /api/process、POST /api/simulate（workpieces=10, seed=42），最后：
# GET http://localhost:8000/api/report/<task_id>?format=html
```
