# EvoCFD 最小运行版

该包包含 `0.1.0rc2+minimal.1` 的 CLI wheel、配置模板和 144 单元顶盖驱动 cavity 小算例。内置了 92 个 OpenFOAM 工具，以及 39 项活跃技能和 25 项基础指南。安装使用 Python 3.11 或更高版本，通常从 PyPI 安装 Pydantic 和 PyYAML 等依赖。安装完即可离线检查。

## Windows PowerShell

从源码安装时进入源码根目录。若下载的是 wheel，则进入 wheel 所在目录，将下列安装命令末尾的 `.` 换成 `./evocfd-0.1.0rc2+minimal.1-py3-none-any.whl`，并将源码根目录的 `.env.example` 一并下载。`init` 要求工作目录新建或为空。重复演示时，从 `doctor` 或 `demo` 开始。

在 Windows 上从源码构建时，建议使用较短的检出路径，例如 `C:\src\EvoCFD`。预构建 wheel 可以省去本地构建步骤。

```powershell
python -m venv .venv
.\.venv\Scripts\python.exe -m pip install .
.\.venv\Scripts\evocfd-project.exe init --workspace ./workspace
.\.venv\Scripts\evocfd-project.exe doctor --workspace ./workspace
.\.venv\Scripts\evocfd-project.exe demo --workspace ./workspace
```

## Linux

```bash
python -m venv .venv
.venv/bin/python -m pip install .
.venv/bin/evocfd-project init --workspace ./workspace
.venv/bin/evocfd-project doctor --workspace ./workspace
.venv/bin/evocfd-project demo --workspace ./workspace
```

`demo` 检查需求解析、参考检索、算例构建、静态验证和技能调用。成功时输出 `status: success`，算例写入 `workspace/artifacts/cases/`，轨迹写入 `workspace/artifacts/traces/`。

若 Python 环境已安装兼容版本的 Pydantic 和 PyYAML，可以用 `python -m venv --system-site-packages .venv` 创建可复用这些依赖的虚拟环境。安装 wheel 时加上 `--no-index` 即可使用本机已有依赖进行离线安装。

## 启动 OpenFOAM 求解

需要另行安装 OpenCFD OpenFOAM v2406。Linux 加载安装目录的 `etc/bashrc` 后运行下列命令。

```bash
.venv/bin/evocfd-project doctor --workspace ./workspace --probe-openfoam
.venv/bin/evocfd-project demo --workspace ./workspace --solve --backend native
```

Windows 通过 WSL 调用 OpenFOAM。将 `.env.example` 复制到 `workspace/.env`，按本机安装调整 `WSL_DISTRO` 和 `WSL_OPENFOAM_SOURCE`。

```powershell
.\.venv\Scripts\evocfd-project.exe doctor --workspace ./workspace --probe-openfoam
.\.venv\Scripts\evocfd-project.exe demo --workspace ./workspace --solve --backend wsl
```

## 接入自己的模型和算例

见[运行算例指南](RUN_A_CASE.md)。在 `workspace` 下，已有完整 OpenFOAM 算例可用 `execute-case` 直接求解。若只有需求文本和网格，用 `run-workflow` 并配置 `workspace/.env`、匹配的求解器及参考库。指南还提供一个不调用模型的完整工作流示例。查阅[验证与技能指南](VERIFICATION_AND_SKILLS.md)可用实际算例调用静态验证，并定位检查规则和技能约束。

论文历史记录在独立复现归档中。解压核心卷后，从 `evidence-core/REVIEWER_GUIDE.md` 开始即可查看逐次记录的例子。需要 MCP stdio 或残差绘图时，可选用 `mcp` 或 `plots` extras。

项目许可待定，见 `LICENSE_PENDING.md`。
