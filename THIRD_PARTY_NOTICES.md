# 第三方工程、模型与许可说明

本工程整合和修改了以下来源。各组件保留各自的版权和许可；本文不把整个整合工程统一重新许可为 MIT。

## 词达人应用基础

- 工程：[LangQi99/cidaren](https://github.com/LangQi99/cidaren)
- 引用提交：[15d0b5e72746101aa95c60cb06241a52cf74db6a](https://github.com/LangQi99/cidaren/tree/15d0b5e72746101aa95c60cb06241a52cf74db6a)
- 用途：Web 控制台、词达人任务处理基础。
- 本工程修改包括：任务隔离的作答记忆、题目及选项匹配、小模型请求与输出适配、模型与平台异常恢复、便携部署和清理工具。

所引用版本未提供独立 LICENSE 文件。上游 README 声明本项目仅供学习交流、不得用于商业用途；该说明随源码和完整发布包保留。完整包内副本位于 `licenses/cidaren-upstream-README.md`。不得将其他组件的 MIT 或 Apache-2.0 许可理解为对上游 cidaren 代码的统一授权。

## 本地模型

- 模型：[Qwen/Qwen3-4B-Instruct-2507](https://huggingface.co/Qwen/Qwen3-4B-Instruct-2507)
- 原作者：Qwen Team。
- 许可：Apache License 2.0。
- 随包形式：Q4_K_M 量化版本，配置本地别名 `english-tutor:4b`。
- 本包参数：上下文 8192 tokens；英语练习系统提示见 `Modelfile`。没有声称重新训练或微调模型。
- 许可副本：完整包 `licenses/Qwen3-4B-Instruct-2507-APACHE-2.0.txt`。

技术报告引用：

```bibtex
@misc{qwen3technicalreport,
  title={Qwen3 Technical Report},
  author={Qwen Team},
  year={2025},
  eprint={2505.09388},
  archivePrefix={arXiv},
  primaryClass={cs.CL},
  url={https://arxiv.org/abs/2505.09388}
}
```

## 模型推理运行时

- 工程：[ollama/ollama](https://github.com/ollama/ollama)
- 随包版本：0.40.13，Windows x64 便携 CLI 和相应 CPU / CUDA 12/13 / Vulkan 文件。
- 许可：MIT；副本位于完整包 `licenses/Ollama-0.40.13-MIT.txt`。
- 使用方式：作为本包独立子进程运行，不要求安装系统级 Ollama，不使用其他实例的模型目录。

Ollama 及其随附推理、GPU 和系统库可能包含其他第三方组件；适用的上游版权和许可不因本工程整合而改变。本包没有捆绑显卡驱动。

## Python 及应用依赖

- 运行时：[CPython 3.14.3](https://www.python.org/downloads/release/python-3143/)，Windows x64 官方嵌入版。
- 许可副本：完整包 `licenses/CPython-3.14.3-LICENSE.txt`，包含 Python 及相关组件声明。

应用运行依赖如下，版本信息也保存在完整包 `licenses/assets-report.json` 和各依赖的 `*.dist-info` 中：

| 依赖 | 随包版本 | 工程 |
| --- | --- | --- |
| Flask | 3.1.3 | [pallets/flask](https://github.com/pallets/flask) |
| Jinja2 | 3.1.6 | [pallets/jinja](https://github.com/pallets/jinja) |
| MarkupSafe | 3.0.3 | [pallets/markupsafe](https://github.com/pallets/markupsafe) |
| Werkzeug | 3.1.8 | [pallets/werkzeug](https://github.com/pallets/werkzeug) |
| blinker | 1.9.0 | [pallets-eco/blinker](https://github.com/pallets-eco/blinker) |
| certifi | 2026.4.22 | [certifi/python-certifi](https://github.com/certifi/python-certifi) |
| charset-normalizer | 3.4.7 | [jawah/charset_normalizer](https://github.com/jawah/charset_normalizer) |
| click | 8.4.0 | [pallets/click](https://github.com/pallets/click) |
| colorama | 0.4.6 | [tartley/colorama](https://github.com/tartley/colorama) |
| idna | 3.15 | [kjd/idna](https://github.com/kjd/idna) |
| itsdangerous | 2.2.0 | [pallets/itsdangerous](https://github.com/pallets/itsdangerous) |
| requests | 2.34.2 | [psf/requests](https://github.com/psf/requests) |
| urllib3 | 2.7.0 | [urllib3/urllib3](https://github.com/urllib3/urllib3) |
| waitress | 3.0.2 | [Pylons/waitress](https://github.com/Pylons/waitress) |

这些依赖分别适用自己的许可，不能仅凭本表替代它们的许可文本。开发测试还使用 [pytest](https://github.com/pytest-dev/pytest)；它不是教师包启动所需组件。

## 账号参数参考工具

- 工程：[ularch/Easy_Cidaren](https://github.com/ularch/Easy_Cidaren)
- 关系：上游 cidaren README 指向的账号参数获取参考。
- 本包不捆绑该工具、不内置抓包服务，也不附带任何人的账号会话。

## 本工程的发布内容

Git 仓库提供修改后的应用源码、适配网关、部署与清理脚本、测试和说明；Release 提供离线运行所需的模型和便携环境。第三方资产的版本、来源和文件摘要见完整包 `licenses/assets-report.json`；逐文件完整性摘要见 `integrity.json`。
