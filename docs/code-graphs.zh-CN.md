# 代码图：有哪几种，CBE 用了哪些

[English](code-graphs.md)

**先说结论。**

- 代码图把关于代码的事实存成节点和边。每种图回答一类问题：哪个文件依赖哪个，哪个函数调用哪个，哪个类继承哪个，一个名字在哪里被用。
- 从 4.0 起，CBE 建调用、导入、包含、引用和继承边。都是可选的；没有图，CBE 照样写出地图。它不再建控制流（CFG）和数据流。
- 边来自三个后端之一：[codegraph](https://github.com/colbymchenry/codegraph)（缺省）、[codebase-memory-mcp](https://github.com/DeusData/codebase-memory-mcp)，两者都没装时由 CBE 用自己的 tree-sitter 语法建一张小图。Tree-sitter 还负责把文件切成块、找出符号。
- CBE 用图做两件事：在图上做 Leiden 社区划分，把互相调用、互相导入的文件放进同一个读取批次；再用 Louvain 给单元做一份候选分组，模型逐层聚合讲解时可以照着用，也可以改。
- CBE 没有用 SCIP 或语言服务器的索引、CodeQL，也没有用按排序裁剪的符号地图。第 3 节写了有记录的理由。
- 调用边是最弱的一环。有一条边只说明后端把这次调用连到了仓内一个目标，不证明连对了；后端连不上的调用根本没有边。第 4 节列出我们知道的。

## 1. 图的种类

| 种类 | 回答什么问题 | 在 CBE 里 |
|---|---|---|
| 调用 | 哪个函数调用哪个？ | codegraph、codebase-memory-mcp，或内置的 `ast` 图（按名字连） |
| 导入 | 哪个文件或包依赖哪个？ | codegraph（在我们的 Python 测试仓上 codebase-memory-mcp 没出导入边）；`ast` 只按写出来的模块或路径记 |
| 包含 | 哪个声明里装着哪个？ | codegraph、codebase-memory-mcp |
| 引用 | 一个名字在调用之外还在哪里被用？ | codegraph、codebase-memory-mcp |
| 继承、实现 | 哪个类型继承哪个？ | codegraph、codebase-memory-mcp |
| 控制流（CFG）、数据流 | 语句按什么次序执行；哪次赋值流到哪次使用 | 4.0 起不再建。CBE 3.x 用 Joern 做的运行留着它们，`cbe query --edges cfg,dataflow` 仍能读。 |

每条边的状态都记成 `resolved`：后端只导出它连上了的调用和导入。连不上的调用直接不记，不记成 `unresolved`。详见 [Generate and query code graphs](reference.md#generate-and-query-code-graphs)。

## 2. 别人怎样建代码图

**按排序裁剪的符号地图（aider）。** Tree-sitter 找出名字在哪里定义、在哪里被用。文件成为图的节点，再按重要性挑出定义，裁到一个 token 预算以内（`--map-tokens`，缺省 1k token）（[文档](https://aider.chat/docs/repomap.html)、[设计文章](https://aider.chat/2023/10/22/repomap.html)）。[aider 的代码](https://github.com/Aider-AI/aider/blob/main/aider/repomap.py)里排序用的是 PageRank。它要的是一段短提示，不是一张完整的图。

**给 agent 用的本地代码索引（codegraph、codebase-memory-mcp）。** 两者都用 tree-sitter 语法解析仓库、跨文件解析名字，把结果存进本地数据库，编码 agent 经 MCP 或命令行去查。[codegraph](https://github.com/colbymchenry/codegraph) 用 Rust 内核解析 20 种语言，在 `.codegraph/` 里存一个 SQLite 文件。[codebase-memory-mcp](https://github.com/DeusData/codebase-memory-mcp) 是单个静态二进制，带自己的索引库。两者都是 MIT 许可。CBE 只把它们当索引器用：读它们的产出，不跑它们的 MCP 服务。

**语言服务器、LSIF 与 SCIP。** 语言服务器按语言精确回答“跳到定义”“找引用”。[LSIF](https://microsoft.github.io/language-server-protocol/overviews/lsif/overview/) 把这些回答存下来，工具不用开着服务器也能用。[SCIP](https://github.com/sourcegraph/scip) 是 Sourcegraph 为同一用途做的新索引格式（[发布说明](https://sourcegraph.com/blog/announcing-scip)）。索引器按语言、事先跑，通常要一个能构建的工程。

**代码属性图（Joern）。** [2014 年的论文](https://mlsec.tu-berlin.de/docs/2014-ieeesp.pdf)把语法树、控制流图和程序依赖图合成一张图。[Joern](https://docs.joern.io/) 为多种语言建这种图并支持查询；[CPG 规范](https://cpg.joern.io/)定义了它的各层，调用图是其中一层。CBE 2.x 与 3.x 用的是 Joern。

**查询式分析（CodeQL）。** [CodeQL](https://codeql.github.com/docs/codeql-overview/about-codeql/) 先从源码抽出一个关系数据库（编译型语言靠观察构建过程），再用 QL 查询。

**社区发现（Louvain、Leiden）。** 这类方法把图分成内部连得紧的几组。[Louvain](https://networkx.org/documentation/stable/reference/algorithms/generated/networkx.algorithms.community.louvain.louvain_communities.html) 是按模块度的启发式算法。[Leiden 的论文](https://arxiv.org/abs/1810.08473)指出 Louvain 可能分出连得很差、甚至连不通的组，而 Leiden 分出的组保证连通。[GraphRAG](https://microsoft.github.io/graphrag/index/default_dataflow/) 用 Leiden 建分层的组，再让模型给每组写摘要。

## 3. CBE 用了什么，没用什么

- **Tree-sitter** 按语法边界切每个文件、找出符号。每个字节都落在某一块里。
- **codegraph**（缺省）或 **codebase-memory-mcp** 给出调用、导入、包含、引用与继承。CBE 跑后端、读它的产出，再按路径、种类和限定名给每个节点一个自己的 `canonical_key`：不管哪个后端建的索引，同一个符号得到同一个键，后端自己的 ID 一律不存。安装与查找顺序见 [Code graph backends](reference.md#code-graph-backends)。
- **内置的 `ast` 图**是两个后端都没装时的退路：调用按名字连，导入按写法记。
- **Leiden**（在 networkx 上的纯 Python 实现）按图边（调用、导入、继承、装饰器）把文件分进读取批次，太小的批并到最近的邻居，并让同一层各批的大小保持在一个均衡信号以内。没有图时用 import 语句和目录。
- **Louvain**（networkx，固定种子）给单元做一份候选分组。边权来自调用与导入、同文件同目录、措辞相近。指向一个单元的边要除以 `ln(e + 入度)`，所以人人都调的工具函数不会把所有人拉进同一个模块（`src/cbe/skeleton.py`）。候选分组只是给模型逐层聚合的提示；发布的树是模型的回答。

| 路线 | 用了吗 | 为什么不用 |
|---|---|---|
| Joern | 4.0 起不用 | 它要 Java 21 或更新、约 1.9 GB 下载，在一个真实 Kotlin 仓上失败，它的数据流生成提示也不读。codegraph 一个包就能装好，在我们 4.0 量数用的 13 个仓上建图都没有 diagnostics。Joern 的控制流原先进讲解提示；去掉它对讲解有没有影响，我们没量。 |
| pyright 的语言服务器 | 装了就用，只管 Python | 订正并补全后端给的边（[做法](reference.md#pyright-for-python)）。它要 Node.js，耗时是只跑后端的好几倍，所以缺省只在限度内跑（10 万处名字、180 秒）。 |
| SCIP、LSIF、别的语言服务器 | 不用 | 设计判断（CBE 没量过）：每种语言各有前提，比如工程能构建、有 `compile_commands.json`、某个 Node 版本，在任意仓上索引器常常跑不起来。跑得起来时更准。以后要接，可以走 pyright 用的同一个钩子（`register_overlay`）。 |
| 在 tree-sitter 上自己做名字解析 | 只作 `ast` 退路 | 设计判断：每种语言一套规则要维护；别的工具公布的准确率是自报的。 |
| CodeQL | 不用 | 没有记录。 |
| 按排序裁剪的符号地图 | 不用 | 目标不同：aider 把地图裁到一个 token 预算；CBE 建一棵覆盖每个单元的模块树。 |

## 4. 语言

`cbe languages` 对下面在真实仓上核过的 7 种语言报 `call_graph: works`、后端 `codegraph`，对 CBE 能解析的其余语言报 `untested`。我们核过的：codegraph 在真实仓上建图没有 diagnostics 的有 Python（7 个仓）、JavaScript（2）、TypeScript（1）、Go（1）、Rust（1）、C#（1）和 C（cJSON 的 4 个文件）。不管图怎样，CBE 能解析的每种语言都能解析和切块（Ruby、Rust、PHP、C# 要 `languages` extra；Kotlin、Swift 要 `languages-community`）。

| 语言 | 在真实仓上用 codegraph 核过 |
|---|---|
| Python | 核过：docker-py、jsonargparse、pint、sanic、tox、graphrag、OpenHands |
| JavaScript、TypeScript | 核过：Chart.js、marktext；tsdown |
| Go | 核过：beszel |
| Rust | 核过：walker |
| C# | 核过：FluentValidation |
| C | 核过：cJSON 的 4 个文件（[reference.md](reference.md#worked-example-cjson-step-by-step) 的工作示例） |
| C++、Java、Ruby、PHP、Kotlin、Swift、TSX | 没核 |

“核过”指建图跑完、没有 diagnostics，并且这张图用在了一次生成里；每个后端漏了多少调用、连错多少，我们没量。静态的名字解析一般看不到经动态派发、反射或回调的调用。C 与 C++ 文件在 CBE 自己切块时不做预处理：宏可能被当成函数，宏多的头文件会被切成粗块。看一张图要读它的 `capabilities` 和 `diagnostics`，不只看大小（[reference](reference.md#generate-and-query-code-graphs)）。整条流程在 Linux x86_64 上测过；codegraph 与 codebase-memory-mcp 都发 macOS 版，我们没跑过。其他限制：[已知限制](../README.zh-CN.md#已知限制)。
