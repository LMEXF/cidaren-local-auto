# 源码、测试与构建

## 源码布局

```text
cidaren/cidaren/              控制台、任务处理、作答历史和应用测试
tutor_gateway.py             本地 OpenAI 兼容网关
tutor_phrase.py              组词请求与输出适配
Modelfile                    4B 模型别名和参数
runtime/gateway/test_*.py     网关离线测试，非模型运行文件
packaging/teacher/
  build_bundle.py            便携包组装和 ZIP 归档
  tools/                     启动、服务管理、自检、清理脚本
  tests/                     打包管理和清理测试
release/                     GitHub 分片合并与解压工具
requirements-dev.txt         开发依赖版本
```

Git 仓库不保存大型模型、完整 Ollama 运行文件、账号配置、密钥、作答记录或运行日志。`release/bootstrap-v1.0.0.zip` 是约 14MB 的固定小文件种子，包含嵌入式 Python 等精确原始文件，供 GitHub 构建服务器补齐官方大文件并复现原 ZIP；它不能单独运行。GitHub 自动生成的源码 ZIP 不能直接作为完整便携包运行。

## 开发环境

建议使用 Windows 10 22H2+ / Windows 11 x64 和 Python 3.14，与当前便携运行环境保持一致。安装开发依赖需要联网；完整发布包的模型运行无需下载依赖。

在仓库根目录打开 PowerShell：

```powershell
py -3.14 -m venv .venv
.\.venv\Scripts\python.exe -m pip install -r requirements-dev.txt
$env:PYTHONPATH = (Resolve-Path .\cidaren).Path
```

`PYTHONPATH` 仅对当前 PowerShell 会话生效。不要将实际账号参数提交到仓库。

## 运行测试

保持上面的 `PYTHONPATH`，在仓库根目录执行：

```powershell
.\.venv\Scripts\python.exe -m pytest .\cidaren\cidaren -q
.\.venv\Scripts\python.exe -m unittest discover -s .\runtime\gateway -p "test_*.py"
.\.venv\Scripts\python.exe -m unittest discover -s .\packaging\teacher\tests -p "test_*.py"
```

完整便携包还会通过 `tools/self_check.py` 执行固定的一组 **152 项离线自检**。这与源码 pytest 自动发现的测试总数口径不同，不应混为同一计数。打包管理与清理测试共 **16 项**；清理测试使用临时测试目录，不应针对真实部署目录手动试删。

## 准备离线资产

构建脚本组装现有的已校验资产，不自动从互联网下载模型或运行环境。

1. 从同版 `v1.0.0` Release 下载分片及合并工具，完成合并和解压。
2. 使用一份**从未启动过**的完整发布包作为资产来源，保留原文件和许可。
3. 从该包将 `runtime/`、`models/`、`licenses/` 原样复制到源码仓库的 `dist/Cidaren4B-Teacher-Windows-x64/`。
4. 不要复制来源包的 `data/`、`logs/` 或任何账号、密钥和作答文件。构建目标中的 `data/`、`logs/` 必须为空。

所需资产版本：

| 资产 | 当前发布版 |
| --- | --- |
| 模型 | Qwen3-4B-Instruct-2507，Q4_K_M |
| 本地模型别名 | `english-tutor:4b` |
| Ollama | 0.40.13，Windows x64，CPU / CUDA 12/13 / Vulkan 文件 |
| Python | 3.14.3，官方 Windows x64 嵌入版，加随包依赖 |
| 资产清单 | 完整包 `licenses/assets-report.json` |

模型必须保留完整 blobs 和 manifests 目录结构，不能只拷贝一个权重文件。不同版本资产混用可能破坏兼容性或完整性校验。

## 组装完整 ZIP

在仓库根目录执行：

```powershell
.\.venv\Scripts\python.exe .\packaging\teacher\build_bundle.py --archive .\dist\Cidaren4B-Teacher-Windows-x64.zip
```

也可使用已配置同版依赖的 Python：

```powershell
python packaging/teacher/build_bundle.py --archive dist/Cidaren4B-Teacher-Windows-x64.zip
```

脚本从源码白名单复制程序和入口，生成 `bundle.json`、逐文件 SHA-256 清单 `integrity.json`、完整 ZIP 及 ZIP 的 `.sha256` 文件。它拒绝将非空运行数据目录或指定的私有配置文件纳入发行包。

不要在发行 staging 目录里启动应用后直接打包。运行测试应使用另行解压的副本；运行后产生的数据不属于发布资产。

## 发布前检查

- 在另一个临时目录完整解压，使用包内 Python 执行 `tools/portable.py check`，确认文件校验和 152 项自检通过。
- 运行 01，确认实际模型调用、Web 页面和三项模型配置正确，账号字段为空。
- 仅在临时副本中测试 02、04、03，确认目录外文件保留。
- 归档只包含预定文件，不包含 `.env`、`settings.env`、`api.key`、历史数据库、累积题库和日志。
- 为 GitHub Release 生成小于平台单文件限制的分片，并同步更新合并脚本中的大小、SHA-256、文件名和版本。分片不是可以单独解压的 ZIP。

首次发布的完整 ZIP 为 4,095,635,067 字节，SHA-256：

```text
80ccd8a5ab2fee4fa92a38c3c25342baa88143c6a7e0c6214a3b341bf3a110ae
```

重新构建后的文件时间戳或内容可能变化，应重新生成并验证哈希，不能沿用旧值。发布流程和用户入口见 [README](../README.md)，来源和许可见 [第三方声明](../THIRD_PARTY_NOTICES.md)。
