<div align="center">

<picture>
  <source media="(prefers-color-scheme: dark)" srcset="https://raw.githubusercontent.com/tomzhu0225/simjecture/main/src/conjecture_solver/web/static/brand/simjecture-lockup-dark.svg">
  <source media="(prefers-color-scheme: light)" srcset="https://raw.githubusercontent.com/tomzhu0225/simjecture/main/src/conjecture_solver/web/static/brand/simjecture-lockup-light.svg">
  <img alt="Simjecture" src="https://raw.githubusercontent.com/tomzhu0225/simjecture/main/src/conjecture_solver/web/static/brand/simjecture-lockup-light.svg" height="42">
</picture>

<p><strong>提出假设 · 数值仿真 · 寻找反例</strong></p>

<p>
  <a href="https://pypi.org/project/simjecture/"><img src="https://img.shields.io/pypi/v/simjecture" alt="PyPI"></a>
  <a href="https://github.com/tomzhu0225/simjecture/actions/workflows/ci.yml"><img src="https://github.com/tomzhu0225/simjecture/actions/workflows/ci.yml/badge.svg" alt="CI"></a>
  <a href="https://doi.org/10.5281/zenodo.21945748"><img src="https://zenodo.org/badge/DOI/10.5281/zenodo.21945748.svg" alt="DOI"></a>
</p>

<p>
  <a href="https://github.com/tomzhu0225/simjecture/blob/main/README.md">English</a> · 简体中文 &nbsp;|&nbsp;
  <a href="https://simjecture.com">在线试用</a> ·
  <a href="https://drawingsword.com/simjecture/zh-cn/research-group-guide.html">中文指南</a> ·
  <a href="https://drawingsword.com/simjecture/demos/index.html">公开案例</a> ·
  <a href="https://github.com/tomzhu0225/simjecture/blob/main/CHANGELOG.md">更新日志</a> ·
  <a href="https://github.com/tomzhu0225/simjecture/blob/main/CONTRIBUTING.md">参与贡献</a>
</p>

</div>

Simjecture 是一个开源科研工作台，用来跑数值仿真、拿反例检验假设、用 Lean 4 检查证明，并直接基于核验过的实验产物撰写论文。

你给定问题、物理范围和时间预算。平时可以在交互模式里和智能体一起跑代码看图；需要长时间探索时切到自主研究，由多智能体蜂群跑对照实验、找反例，并交给独立评审核查。

<p align="center">
  <a href="https://raw.githubusercontent.com/tomzhu0225/simjecture/main/docs/_static/architecture/research-loop.pdf">
    <img alt="反例驱动的自主科研循环与独立评审" src="https://raw.githubusercontent.com/tomzhu0225/simjecture/main/docs/_static/architecture/research-loop.png" width="92%">
  </a>
</p>

## 自主研究与多智能体并行集群（Swarm）

在**自主研究**中，智能体会自行设计实验、检查数值对照并寻找反例。按结束模式不同，反例成立后可以直接结案（`answer`，网页默认），也可以提出最小修正并用新算例重新验证（`repair`，命令行默认）。冻结的代码、输入、命令和输出哈希都会交由独立评审核查后才算通过。

v0.9.0 默认开启**多智能体并行集群（Swarm）**。主代理可以按需派出多路隔离的子节点并行做分析、编程和验证；子节点在沙箱里仅以只读方式访问输入，所有产出必须通过 SHA-256 核验才能写入主研究库。

<p align="center">
  <img alt="Simjecture 多智能体并行集群：隔离探索沙箱与 SHA-256 哈希核验" src="https://raw.githubusercontent.com/tomzhu0225/simjecture/main/docs/_static/readme/v090-swarm-zh.png" width="100%">
</p>

更多说明：[研究循环](https://drawingsword.com/simjecture/concepts/research-loop.html) · [证据与评审](https://drawingsword.com/simjecture/concepts/evidence-and-claims.html) · [督导与预算控制](https://drawingsword.com/simjecture/how-to/minimal-oversight.html#instrument-registration-recovery)。

**本地双智能体协同。** 在模型选择器里勾选「开启智能体 2」，分别配置模型和蜂群策略，再选择「对抗迭代」（起草后交替审查和修订）、「并行仲裁」（各自作答再由一方整合）或「分工接力」（分配设计、执行和验收）。两个偏好栏可留空。每个阶段只向执行该阶段的智能体附加对应偏好。双方共享项目文件，建议在只读任务中使用并行仲裁。

智能体 2 的设置在当前浏览器中按对话保存。「应用到全部」会同步到当前工作区的已有对话。关闭智能体 2 时只同步开关，智能体 1 的蜂群策略始终按对话保留。每个阶段都会单独调用模型，并在本机保存提示词，请勿在偏好中填写密钥。[桌面预览](media/dual-agent/desktop.png) · [窄屏预览](media/dual-agent/narrow.png)

## 常驻会话池、本地关联目录与 `/btw`

**常驻会话池。** 智能体会话常驻内存并提前预热，不再每轮冷启动重载上下文，追问与中途转向可以即时续接。

<p align="center">
  <img alt="每轮冷启动与常驻会话池对比" src="https://raw.githubusercontent.com/tomzhu0225/simjecture/main/docs/_static/readme/v090-sessions-zh.png" width="100%">
</p>

**本地关联目录、`@` 引用与 `/btw`。** 按只读或可写权限挂载本地代码与论文目录，保持原目录干净；用 `@` 引用历史对话与实验产物，随时用 `/btw` 基于只读快照开多标签小窗查公式、查报错或查文献，不打断也不污染主线。

<p align="center">
  <img alt="本地目录关联、@ 引用与 /btw 旁路多标签问答" src="https://raw.githubusercontent.com/tomzhu0225/simjecture/main/docs/_static/readme/v090-workflow-zh.png" width="100%">
</p>

## 求解器、Lean 4 与 LaTeX 论文写作

**求解器与算力。** Python 常用库（NumPy、SciPy、pandas、Matplotlib、PyVista）装好就能用。其它专业工具都在**科研工具**里，可以在本机沙箱或 [SSH 计算节点](https://drawingsword.com/simjecture/how-to/ssh-workers.html) 上跑：

<p align="center">
  <img alt="按学科分类的科研工具页面" src="https://raw.githubusercontent.com/tomzhu0225/simjecture/main/docs/_static/readme/v090-tools-shelves-zh.png" width="100%">
</p>

- **等离子体与磁流体：** WarpX（CPU / CUDA）、FLASH、SOLPS-ITER、JOREK、DINA-PS、ITER 诊断包
- **流体力学：** Warp-LBM GPU [圆柱绕流](https://drawingsword.com/simjecture/how-to/cylinder-flow.html)（由 [Zifei Meng](https://github.com/ZifeiMengSPH) 贡献）
- **CAD、光学、网格与有限元：** [FreeCAD、Gmsh、Elmer](https://drawingsword.com/simjecture/how-to/cad-and-simulation.html)；Windows 适配器支持 [CST](https://drawingsword.com/simjecture/how-to/cst-windows.html)、SOLIDWORKS 与 Zemax OpticStudio（ZOS-API）
- **材料与辐射物理：** [Quantum ESPRESSO DFT](https://drawingsword.com/simjecture/how-to/quantum-espresso.html)、Frankfurt FEOS、Material EOS / 不透明度、FAC 原子物理

**Lean 4 + Mathlib。** 解析推导和离散守恒律可以直接用 Lean 4.24 和 Mathlib 检查，每次都会保存 `.lean` 源码、零 `sorry` 检查结果以及传递依赖到的全部公理（`propext`、`Classical.choice`、`Quot.sound`）。

<p align="center">
  <img alt="工作台里的 Lean 4 有限体积守恒律检查" src="https://raw.githubusercontent.com/tomzhu0225/simjecture/main/docs/_static/readme/v090-lean-proof.png" width="100%">
</p>

**LaTeX 与 PDF 写作。** 仿真跑完需要整理成文时，可以直接在实验文件旁边编辑 `.tex` 和 `.bib`，支持分栏实时看 PDF、存快照、做词级与 `latexdiff` 对比，插入的图表自动关联回对应实验记录。本地支持 `tectonic` 或 TeX Live，[simjecture.com](https://simjecture.com) 已内置隔离运行的 TeX Live、XeLaTeX 与中文字体。

<p align="center">
  <picture>
    <source media="(prefers-color-scheme: dark)" srcset="https://raw.githubusercontent.com/tomzhu0225/simjecture/main/docs/_static/readme/v090-writing-split-dark.png">
    <source media="(prefers-color-scheme: light)" srcset="https://raw.githubusercontent.com/tomzhu0225/simjecture/main/docs/_static/readme/v090-writing-split-zh.png">
    <img alt="LaTeX 源码编辑与实时 PDF 编译分栏预览" src="https://raw.githubusercontent.com/tomzhu0225/simjecture/main/docs/_static/readme/v090-writing-split-zh.png" width="100%">
  </picture>
</p>

## 与裸版 CLI 智能体的公平对照评测

在 v0.9.3 中，我们对照前沿模型脚手架反模式（每轮破坏 KV 缓存、冗长仪式化提示词、多角色冷启动、本地求解器串行争用）进行了系统重构，并在完全公平的条件下（同一模型 `gemini-4-neon-medium`、完全相同的原始文件、已安装求解器、提示词与时间预算）完成了 **64 组独立审计的实测对照**：

| 评测任务（公平对照） | 裸版 `agy` | Simjecture v0.9.2 | **Simjecture v0.9.3（去束缚版）** | 核心结论 |
|---|---|---|---|---|
| **交互式 QE 7.4 DFT（`fcc-Ni`，600s/轮）** | `0/2`（`0.000`），`1,691.8s` | `0/2`（`0.456`），`1,805.5s`，`300.9k` 未缓存 | **`3/3`（`1.000`），`1,256.4s`（`-25.7%`），`102–142k` 未缓存** | 校准后的 QE 技能 + 持久化工作区将通过率从 `0/2` 提升至 `3/3`，首步缓存命中率 `90–94%` |
| **交互式杂乱实验室知识库（265 份文档 / 15.6 MB + 勘误）** | `2/2`（`1.000`），`282.1s`，`878.8k` 提示词，`0` 回执 | `2/2`（`1.000`），`333.6s`，`284.0k` 未缓存 | **`2/2`（`1.000`），`244.9s`（`-13.2%`），`873.9k` 提示词** | 耗时、提示词总量与步数（`17.5` vs `20.0`）全面胜过裸版，并自动产出 `18.0` 次 MCP 检索与 `6.5` 条引用核验回执 |
| **自主 2D 电阻 MHD 扫参 + LaTeX/PDF（`2700s`）** | `2/2`（`1.000`），`518.3s`，`107.8k` 未缓存 | `2/2`（`1.000`），`907.7s`，`493.1k` 未缓存（`6` 会话） | **`2/2`（`1.000`），`557.0s`（`1.07×`），`202.3k` 未缓存（`-59.0%`）** | Worker 未缓存仅 `117.1k`（`1.09×` 裸版）+ `<= 48 KB` 内联独立只读评审（`85.1k`，`2` 会话） |
| **自主 QE 7.4 PBE+U 反铁磁 NiO（`1800s`）** | `2/2`（`1.000`），`1,635.7s`，`131.5k` 未缓存 | `0/1`（`0.9625`），`1,801.1s`，`1,440.6k` 未缓存（`8` 会话） | **`t1: 1.000`（`approved`），`1,751.8s`，`281.4k` 未缓存（`-80.5%`）** | 相比 v0.9.2 节省 `5.12×` 未缓存 token，`14/14` 组 Bubblewrap 沙箱 SHA-256 QE 算例全过（`t2` 在 `1800s` 耗尽，评审零浪费） |

*适用边界说明：*对于短小独立的纯 Python 脚本，前沿模型裸跑本身就能拿到 `1.000` 且没有独立评审的冷启动开销。Simjecture 的真正优势在于裸版 CLI 力所不及的场景：带自动核验回执的本地预索引知识库、面向专业 HPC/DFT 求解器的领域工作流、Bubblewrap + SHA-256 可复现溯源以及独立只读冷启动评审。

## 公开案例

- [**Qin-1 硬件设计 → 3D 等离子体**](https://drawingsword.com/simjecture/demos/qin1-hardware-plasma.html)：FreeCAD → Gmsh → Elmer → 3D WarpX。改进后的双馈电线圈在保持 **97.8% 阵列电流**时把上游横向场提高了 **33–34%**，同时 5 组等离子体对照找出了 11–71% 的通量网格敏感度（[3D 交互视图](https://drawingsword.com/simjecture/_static/demos/qin1/viewer.html)，[原始记录](https://github.com/tomzhu0225/simjecture/tree/main/demos/qin1_multiphysics)）。
- [**FLASH → WarpX 动理学耦合**](https://drawingsword.com/simjecture/demos/flash-warpx-patch.html)：把 MHD 电流片交给局域 WarpX PIC 计算，新粒子种子和数值对照确认了有限动理学压力偏离。
- [**磁岛合并重联率**](https://drawingsword.com/simjecture/demos/island-coalescence.html)：用 FLASH 跑电阻 MHD，带数值对照和独立评审确认的反例。
- [**开普勒轨道精度**](https://drawingsword.com/simjecture/demos/kepler-energy.html)：纯 Python ODE 小例子，检验“能量误差小是不是就代表轨道准”（找到 5 组反例、4 组修正验证，本地可直接复现）。
- [**8 卡 GPU 48 小时 FRC 长程测试**](https://drawingsword.com/simjecture/research/frc-48-hour-campaign-20261014.html)：两天多卡压测，公开了模型调用账单和控制器复盘。

<table>
  <tr>
    <td width="50%" align="center">
      <a href="https://drawingsword.com/simjecture/demos/qin1-hardware-plasma.html">
        <img src="https://raw.githubusercontent.com/tomzhu0225/simjecture/main/docs/_static/demos/qin1/plasma_hardware_overlap.png" alt="Qin-1 导体几何与 3D 等离子体密度" width="100%">
      </a>
      <br><sub>Qin-1：导体几何与 3D WarpX 等离子体密度</sub>
    </td>
    <td width="50%" align="center">
      <a href="https://drawingsword.com/simjecture/demos/flash-warpx-patch.html">
        <img src="https://raw.githubusercontent.com/tomzhu0225/simjecture/main/docs/_static/demos/fresh-v070-coupled-fields.png" alt="FLASH 到 WarpX 耦合场与数值对照" width="100%">
      </a>
      <br><sub>FLASH → WarpX：MHD 交接、动理学场与数值对照</sub>
    </td>
  </tr>
</table>

## 试一下

**网页版：** 直接打开 [simjecture.com](https://simjecture.com)。上面已经装好了 11 个隔离运行的工具（WarpX CUDA、FLASH 4.8、Warp-LBM、ITER 工具包、FreeCAD、Gmsh、Elmer、FEOS、Material EOS、Lean 4.24 + Mathlib、LaTeX & PDF），自带每日免费额度的模型与算力。用 GitHub 登录可以保留项目和上传的文件。

**本地装（Linux / WSL）：**

```bash
curl -fsSL https://github.com/tomzhu0225/simjecture/releases/latest/download/install.sh | bash
```

以后直接运行 `~/simjecture/start-workspace` 打开，研究文件存在 `~/simjecture/artifacts/projects`。在**知识库 → 关联文件夹**里可以把本机论文和代码库接进来跨对话检索，不用自己配向量服务。界面支持中英文切换。

文档：[中文安装与课题组指南](https://drawingsword.com/simjecture/zh-cn/research-group-guide.html) · [第一次自主研究](https://drawingsword.com/simjecture/getting-started/first-run.html) · [命令行模式](https://drawingsword.com/simjecture/how-to/headless-studies.html) · [接入自定义工具](https://drawingsword.com/simjecture/how-to/guided-commissioning.html) · [Conjecture 1 监控](https://drawingsword.com/simjecture/how-to/scientific-attention.html) · [安全说明](https://github.com/tomzhu0225/simjecture/blob/main/SECURITY.md)。

## 参与贡献、引用与协议

欢迎拿自己的真实课题来测，或者帮忙接求解器、写基准和修 bug。详情看 [CONTRIBUTING.md](https://github.com/tomzhu0225/simjecture/blob/main/CONTRIBUTING.md) 或直接[提 Issue](https://github.com/tomzhu0225/simjecture/issues)。

引用格式见 [CITATION.cff](https://github.com/tomzhu0225/simjecture/blob/main/CITATION.cff)，记得标上版本号和 Git commit（[Zenodo DOI](https://doi.org/10.5281/zenodo.21945748)）。Copyright 2026 Bowen Zhu and contributors，[Apache 2.0](https://github.com/tomzhu0225/simjecture/blob/main/LICENSE) 开源（[第三方说明](https://github.com/tomzhu0225/simjecture/blob/main/THIRD_PARTY_NOTICES.md)）。
