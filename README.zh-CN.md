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
- **CAD、网格与有限元：** [FreeCAD、Gmsh、Elmer](https://drawingsword.com/simjecture/how-to/cad-and-simulation.html)；实验性 Windows 适配器支持 [CST](https://drawingsword.com/simjecture/how-to/cst-windows.html) 和 SOLIDWORKS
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
