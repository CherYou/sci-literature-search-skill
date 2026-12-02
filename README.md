# sci-literature-search-skill

面向 Codex、DeepSeek Harness 等 Agent 的学术论文搜索 Skill。给出一个研究问题，Agent 会按任务选择检索路径，回到原文核验，并交付带稳定链接和证据位置的论文表。

## 快速开始

> 请阅读 <https://github.com/CherYou/sci-literature-search-skill> 的「快速开始」说明，并将 `sci-literature-search` 安装到我当前的 Agent 中。

下载仓库中的 [SKILL.md](.agents/skills/sci-literature-search/SKILL.md)，放到目标项目的 `.agents/skills/sci-literature-search/SKILL.md`，在该项目开启能使用网页或学术搜索的新会话。如果使用其他支持自定义指令的 Agent，也可以直接加载这个文件。使用宿主原生搜索即可开始，无需 API 密钥。

可以从这三个问题开始：

| 我想做什么 | 可以怎样提问 |
| --- | --- |
| 初识一个领域 | 我在写关于劳动力市场求职中人际关系的综述，帮我找几篇论文。我想先读经典，再看近期的实证研究。 |
| 根据线索找一篇论文 | 我在找一篇把车辆轨迹编码成离散动作的论文，记得动作向量的前三个主成分解释了大约三分之一的方差。是哪篇？ |
| 找同时满足多个条件的一组论文 | 帮我找 2022–2025 年用大模型检测虚假信息的论文，优先少样例提示。哪些在同一次跨域测试中比较了非大模型基线，还报告了 F1？ |

对于入门问题，Agent 从代表作、综述与近期论文梳理阅读顺序。多条件查询按独立方向扩展候选，再核对同一项实验是否满足所有硬条件。找回单篇论文时，先通过少见线索缩小范围，再用另一条独立线索核对原文。宿主支持子 Agent 时，可以把互不依赖的分支并行处理。

## 可选的 DeepXiv 与百度学术工具

需要这两个额外来源时，先克隆仓库。安装器使用 Python 3.11 或更高版本，只依赖标准库。

```sh
git clone https://github.com/CherYou/sci-literature-search-skill.git
cd sci-literature-search-skill
python install.py --project "../my-research" --setup-keys
```

把 `../my-research` 替换为你的项目目录。安装器复制 Skill，为 Codex 写入项目级 MCP 配置，并生成 DeepSeek Harness 的启动补丁。在目标项目中打开 Codex，或运行安装器打印的 `dsh web --patch` 命令。更新已有安装时添加 `--update`。

按需设置 `DEEPXIV_API_KEY` 或 `BAIDU_API_KEY`。安装器支持隐藏输入，默认保存在用户目录的 `~/.config/sci-literature-search/keys.env`；已有私有配置文件可通过 `--keys-file` 指定。DeepXiv 提供 arXiv 搜索与正文读取，百度学术工具通过百度千帆搜索学术题录。

## 输出格式

**一、检索过程**用一两句说明查过的来源、影响结果的换词或尚未覆盖的范围。**二、相关文献与核验结果**以论文表为主，每篇列出题名与作者、阅读理由或待核主张、一个稳定链接、原文定位和证据状态。

证据状态针对具体主张。能在正文中定位的结论标为「原文已证实」或「原文明确反驳」，尚待阅读的标为「尚未核查」，只能取得题录或摘要的标为「访问受限（仅题录/摘要线索）」。

## 本地测试

```sh
python -m unittest discover -s tests -v
```
