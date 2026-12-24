<h1 align="center"><img src="docs/media/logo.svg" width="40" height="40" alt="" align="absmiddle">&nbsp;Codebase Explorer</h1>
<p align="center">Codebase Explorer 把一个源码仓变成分层的模块地图：人从上往下读得进去，编码 agent 在里面查得到东西。</p>
<p align="center"><a href="README.md">English</a> | <b>简体中文</b></p>
<p align="center">
<a href="LICENSE"><img alt="License: MIT" src="https://img.shields.io/badge/license-MIT-blue.svg"></a>
<a href="pyproject.toml"><img alt="Python 3.12 与 3.13" src="https://img.shields.io/badge/python-3.12%20%7C%203.13-blue.svg"></a>
<a href="https://github.com/zlxdengtianhei/codebase-explorer/actions/workflows/wheel-install.yml"><img alt="CI" src="https://github.com/zlxdengtianhei/codebase-explorer/actions/workflows/wheel-install.yml/badge.svg"></a>
</p>

<!-- 3.0 的片子。发布本 README 时把文件 walkthrough-tsdown-3.0.mp4 传到该 release。 -->
https://github.com/zlxdengtianhei/codebase-explorer/releases/download/walkthrough-3.0.0.dev0/walkthrough-tsdown-3.0.mp4

<p align="center">2 分 25 秒、带配音，一条命令生成、不调模型：tsdown 的地图从它的讲解里长出来，六个系统，再挑一个模块讲到它的两个函数，最后是 <code>cbe find</code>、<code>cbe query</code> 和 <code>cbe source</code>。<br><a href="https://zlxdengtianhei.github.io/codebase-explorer/?data=flask">交互地图（v4.2.2）</a> · <a href="https://zlxdengtianhei.github.io/codebase-explorer/reader/flask/">两栏 Flask 阅读站</a> · <a href="https://zlxdengtianhei.github.io/codebase-explorer/reader/cjson/">cJSON 阅读站</a> · <a href="docs/videos.md">全部片子与各自的生成方法</a></p>

文件树只告诉你文件在哪，不告诉你每一块是干什么的。CBE 把仓库读一遍，给每个函数、方法和类写一段短讲解，再只拿这些讲解、一层一层聚成树：整个仓是干什么的、有哪几个系统、每个系统里的模块、模块里的函数。页面上放的是文字；签名、调用边和源码行用三条命令查，所以页面短，事实准。人从顶往下读这张地图；编码 agent 从 `docs/INDEX.md` 起，按名字查。

**花多少、哪些没做得更好。** 用同一个模型（DeepSeek V4.1 Flash）在同样 11 个仓上生成文档（CBE 是 4.4 之前的版本，`explain-tests=on`：测试代码也讲，跳过 0 个文件），CBE 花 2.24 美元，[RepoDoc](https://github.com/SYSUSELab/RepoDoc) 花 2.52 美元，CodeWiki 2.0 花 22.09 美元（同一张假设价表折算，不是账单）：和我们跑过的两个同类里较省的 RepoDoc 同价，约为 CodeWiki 2.0 的十分之一。每仓生成用时 4—25 分钟，CodeWiki 2.0 是 38 分钟到 4 小时 18 分（12 个仓）。代码有了新提交后，`--update` 更新地图花的 token 中位数是全量重生成的 22%（8 个仓，上游真实提交）；CodeWiki 2.0 也有增量更新，占它自己全量的比例和 CBE 相近。没有证据表明地图让回答更好：11 个仓 115 道题上，CBE、CodeWiki 2.0、RepoDoc、只给源码，分数未证明有差异，也没能证明 CBE 不比 CodeWiki 2.0 差；两家读者模型里有一家用 CBE 时比用 CodeWiki 2.0 多读 22% 的输入 token。在 CodeWikiBench 上 CBE 比 CodeWiki 2.0 低（满分 100）：不开 `--build-page` 低 3.8 分，开了低 2.65 分，缺的多是构建、打包和安装。每个数的条件见[效果怎样](#效果怎样)与[成本](#成本)。

**想试一下：** `uv tool install codebase-explorer`（需要 Python 3.12 或 3.13）。然后二选一：在 Claude Code 里用你自己的订阅生成；或在命令行接任意 OpenAI 兼容的端点生成（模型用 `--model` 指定）。步骤见[快速上手](#快速上手)。

## 能得到什么

- **一次读得完的地图。** `docs/INDEX.md` 先列每个系统，下面缩进列它的模块，每个一行说明它负责什么。整页控制在约 1,500 token；两层放不下时只列顶层，并在页上说明原因。
- **按 token 预算切页，只有文字。** 树和讲解只写一次；程序在渲染时按 2,500 token 的预算切页，一个组的子树放得下就印成同一页里的小节。页写它负责什么、一段摘要、页上没印的孩子，再给每个函数、方法和类一段讲解。页标题下还写一行成员所在的全部文件，按成员多少排：3.0 的实验里，模型读没写路径的页面时猜错过文件路径。
- **树从讲解里长出来，一层一层。** 模型聚的是讲解，不是源码；每一层由程序检查。有几层由模型的回答决定：某层不超过八组，就是顶层。
- **事实来自命令，不来自模型。** `cbe find`、`cbe query` 和 `cbe source` 按页面上的名字查。`cbe source` 与 `cbe query` 打印的是工作区里此刻的代码，不是存下的副本：CBE 用 tree-sitter 重新解析文件，上面的行挪了也找得到这个符号；类属性（如 `Flask.default_config`）只印它自己那条赋值，不印整个类。工作区读不到时命令直说并且不打印，从不退回旧文本。`cbe query` 还拿这份实时源码核对讲解里点到的常量和缺省值。
- **提交后做更新，不用整份重跑。** `--update RUN` 保留源码未改单元的讲解，只重讲改了和新增的单元。新单元并进地图里已有的组，只重问这次改动碰到的组；上面的组，只有孩子的文字或名单变了才重问。
- **一条命令生成讲解视频。** `cbe video` 把一次跑完的结果变成两三分钟带画面和配音的片子。讲稿由程序从地图自己的文字拼出来，所以不调模型，同一份结果每次得到同一支片子。

下面是真实生成的 `docs/INDEX.md` 里那一节 `Modules`（tsdown，最终 3.0 运行，未改动）：

```markdown
## Modules

- [**Build execution and output**](nodes/build-execution-and-output.md) — Coordinates build orchestration, hooks, option and plugin assembly, output naming and addons, reports, and executable packaging workflows.
- [**Configuration resolution and types**](nodes/configuration-resolution-and-types.md) — Resolves user and workspace configuration, loads files, merges defaults, and defines public and resolved configuration models.
- [**Package dependencies and validation**](nodes/package-dependencies-and-validation.md) — Classifies dependency externalization, coordinates package bundles, generates exports, reads metadata, and runs lint and type validation.
- [**Filesystem and asset pipeline**](nodes/filesystem-and-asset-pipeline.md) — Handles entry resolution, watch-mode chunks, output cleaning, shared filesystem helpers, and asset copy rules.
- [**Shared utilities and logging**](nodes/shared-utilities-and-logging.md) — Provides reusable general helpers, shared utility types, and logger construction, formatting, and output behavior.
- [**Command and interactive UI**](nodes/command-and-interactive-ui.md) — Exposes command-line entry and debug controls, starts the optional devtools UI, and handles watch-interface shortcuts.
```

那一页停在一层，并在页上写了原因：两层要约 2,014 token，超过这页 1,500 token 的预算。两层放得下时，页面会把每个模块列在它的系统下面；页再列自己没有印出的孩子。

完整在线 v4.2.2 示例：[Flask 两栏阅读站](https://zlxdengtianhei.github.io/codebase-explorer/reader/flask/)（[examples/flask](examples/flask/docs/INDEX.md) 为 v2.2 冻结旧归档）。更多见[示例与文档](#示例与文档)。

## 快速上手

CBE 在 PyPI 上叫 `codebase-explorer`。CBE 需要 Python 3.12 或 3.13。有两种跑法，结果都是同一个 `docs/` 目录。常用的是 A：编码 agent 读 skill，用你自己的订阅干完活。B 给脚本和批量跑用。

**A. 常用：在编码 agent 里，用你自己的订阅。** 下面以 Claude Code 为例；skill 让子代理用它所在宿主能开的最低思考强度写讲解，宿主允许就关掉思考。分层与总览这两类任务要做决定（树的形状、整仓那一页），所以给它们宿主的低档而不是关思考。

1. 安装：`uv tool install codebase-explorer`（或 `pipx install codebase-explorer`）。`find`、`query`、`source` 用相对 `--run-dir`，以及 `cbe stale`，需要 2.3.0 或更新。
2. 可选，要更好的调用图才需要：装 [codegraph](https://github.com/colbymchenry/codegraph)（MIT；`npm i -g @colbymchenry/codegraph`，或它的独立安装脚本，见[调用图](#调用图)）。`cbe graph setup --check` 报 CBE 找到了哪些图后端。不装，CBE 自己建一张小一些的图。
3. 在项目里装 skill：`cbe-install install --host claude-code`。
4. 在那里启动 Claude Code，说：“Use the codebase-explorer skill to generate documentation for this repository.”
5. agent 先报这次计划的文件数、token 数、模块数和任务数，再跑子代理，最后核验结果。测试文件默认跳过：计划会报跳过几个，并逐个列在 `<run_dir>/docs/SKIPPED_TESTS.md`。要连测试一起讲，就让它加 `--explain-tests`。
6. 打开 `<run_dir>/docs/INDEX.md`。`run_dir` 由 agent 报出。
7. agent 会问要不要往仓库的 `AGENTS.md` 或 `CLAUDE.md` 加三行（2.3.0 或更新）。加了以后，之后在这个仓里干活的 agent 会先读 `INDEX.md`（三个新开的 Claude Code 会话这样做过；见 [docs/running.md](docs/running.md#use-the-generated-docs-from-an-agent)）。

别的 agent 装同一个 skill：`cbe-install install --host` 接受 `claude-code`、`opencode`、`pi`、`codex` 和 `dsh`。端到端跑过的：Claude Code（见[成本](#成本)）；OpenCode 和 Pi 各在一个 22 文件的样本仓上跑过一次（Pi 那次的任务由我们机器上的派发 skill 交给独立的 Pi 会话，Pi 自己没有子代理）；OpenCode 还跑了[效果怎样](#效果怎样)里的 3.0 对比。`codex` 和 `dsh` 只验过能装上 skill，没端到端跑过。Devin 没有对应的 `--host` 值，我们没端到端测过。细节见 [docs/running.md](docs/running.md#generate-through-a-host-agent)。

**B. 给脚本和批量跑：在命令行接任意 OpenAI 兼容的端点。** 没有缺省模型：必须用 `--model` 指定。

1. 按上面第 1 步安装。
2. 把 key 放进环境变量：`export CBE_API_KEY=...`
3. 可选：建调用图（`cbe graph build /abs/repo --output /abs/graph.json`；找得到 codegraph 就用它，见[调用图](#调用图)）。
4. 生成。路径要用绝对路径：

   ```sh
   cbe generate /abs/repo --model MODEL --base-url https://your-endpoint.example/v1 \
     --api-key-env CBE_API_KEY --graph /abs/graph.json --run-dir /abs/run
   ```

5. 打开 `/abs/run/docs/INDEX.md`。去掉 `--graph` 就是不建调用图跑。测试文件默认跳过（第一次调模型之前就列在 `/abs/run/docs/SKIPPED_TESTS.md`）；要连测试一起讲，加 `--explain-tests`。

然后按名字查。改一个函数之前，在仓库里直接按名字问；最近一次完成的运行会自动找到：

```sh
cbe query url_for                                 # 它做什么、谁调用它、哪些测试碰到它、它的代码
cbe query config file discovery                   # 不知道名字时，给几个词
cbe query --brief url_for                         # 同样的内容放在一张短卡上，删掉多少都会写明
```

运行目录在别处时，`RUN` 是它的绝对路径，ID 是 `find` 输出的第二列：

```sh
cbe find   --run-dir "$RUN" --term url_for
cbe query  --run-dir "$RUN" --id 'src/flask/helpers.py::function::url_for'
cbe source --run-dir "$RUN" --id 'src/flask/helpers.py::function::url_for' --context 2
```

其余命令和选项见 [docs/reference.md](docs/reference.md)。

## 怎样工作

```mermaid
flowchart TD
  A["冻结源码：一份带哈希的副本"] --> B["Tree-sitter 在每个文件里按语法边界切开"]
  B --> C["codegraph、codebase-memory-mcp 或内置的<br/>tree-sitter 图：调用与 import（可选）"]
  C --> D["模型给每个函数、方法、类写一段短讲解，<br/>一批一批写"]
  D -->|"有符号被跳过"| D2["程序只补问那几个；<br/>源码的读取不超过源码的 1.5 倍"]
  D2 --> D
  D --> F["模型一层一层把讲解分组；<br/>它不读源码，只读讲解和下一层"]
  F --> E["程序检查这一层：每个成员归一组；<br/>组大小与摘要长度只记读数"]
  E -->|"还要往上一层"| F
  E -->|"只剩八组以内：到顶了"| G["模型读顶层各组，写整仓那一页"]
  G --> H["程序写出 INDEX.md、页、catalog.json"]
  classDef program fill:#dff7f3,stroke:#0f9b8e,color:#0f1b2d
  classDef model fill:#fff0cc,stroke:#c98a00,color:#0f1b2d
  class A,B,C,D2,E,H program
  class D,F,G model
```

青色步骤是普通程序，不调模型。黄色步骤调模型。

- **冻结。** CBE 留一份模型读过的源码的带哈希副本，之后 `cbe stale` 和 `--update` 靠它判断改了什么。
- **切分。** Tree-sitter 按语法边界切每个文件。每个字节都落在某一块里。
- **分批。** 按文件之间调用、import、继承的紧密程度把文件分进读取批次（在图上做 Leiden 社区划分；没有图时按 import 语句和目录），一批里放的是该在一起的代码。
- **讲解。** 只有这一步读源码。模型给每个函数、方法和类写一段讲解，长短跟着单元做的事走：取值函数一句话，编排多步的函数写清步骤和条件。长度只记读数，不因长而退回重写。符号用清单里的短编号点名，它造不出 ID。模型跳过的符号，程序只补问那几个。测试代码默认不讲，要讲就加 `--explain-tests`；它们只进索引，`cbe query` 会列出碰到某个符号的测试。运行中嵌入的源码要超过源码的 1.5 倍时不再补问，缺的列为“未讲”。
- **分组。** 模型读讲解、从不读源码，把讲解聚成模块：每组一个两到六词的标题、一句负责什么、两三句摘要。它还拿到程序给的候选分组和调用次数，可以拆、并、挪；关联组例外：声明和它的实现、测试和它测的代码（加了 `--explain-tests` 时）、头文件和它的源文件，始终留在同一组（程序在切分之前就把它们并好）。再往上一层，把那些模块按同样办法聚。每层答完由程序检查：每个成员恰好归一组。组大小（2 到 12）和摘要长度只记成读数，答案照模型写的保留。某层只剩八组以内，就是顶层。
- **收顶。** 模型读顶层各组，写整仓那一页：谁在用这些代码、它解决什么、从哪读起。
- **渲染。** 程序写出 `docs/INDEX.md`、各页、`DEPENDENCIES.md` 和 `RUN.md`，以及 `find`、`query`、`source` 读的 `catalog.json`。页在渲染时按 2,500 token 的预算从冻结的讲解切出：同一次运行可以换预算重渲染，或用 `--pages group`（每个树节点一页）、`--pages wide`（同样的预算、更少的导航层级；4.6.1 起弃用），不调模型；`RUN.md` 记下用的切法。重渲染或更新让某页改名或消失时，`docs/redirects.json` 和旧路径上的一个短页指向新页，旧链接不会断。`RUN.md` 写明有哪几层、程序切过并过什么、读了预算。

复查讲解是可选项，缺省关掉：`--review`（单写 = 抽最大的一批看，那批有问题就全看）或 `--review all` 让第二个模型对着源码检查讲解，被点出的批整批重写一次。在 flask 上抽查一次是这次输入 token 的 14%，全看要多约 80%（两个数都是 2.3.0 量的，`explain-tests=on`，跳过 0 个测试文件；复查代码这轮没改）。哪几批看过、看到什么，写在 `RUN.md` 里。

跑完之后，人或编码 agent 这样读结果：

```mermaid
flowchart LR
  A["A：编码 agent 读 skill；<br/>它的子代理写讲解、做分组"] --> D["运行目录里的 docs/"]
  B["B：cbe generate 接<br/>OpenAI 兼容端点"] --> D
  D --> I["INDEX.md：各系统，以及每个模块一行"]
  I -->|"打开一页"| M["页：一个或几个组，<br/>每个函数一段讲解"]
  I -->|"按名字查"| N["cbe find：符号的 ID"]
  M -->|"要事实，不要散文"| N
  N --> Q["cbe query：签名与调用"]
  N --> S["cbe source：此刻的代码，<br/>从工作区重新解析找到"]
```

## 生成讲解视频

```sh
cbe video --run-dir "$RUN" --out /abs/film [--modules 2] [--seconds 175] [--plan-only]
```

片子照地图的阅读顺序走：先整体用途，再逐个系统，再挑最多两个模块一路讲到函数，最后一页讲三条查代码的命令。它只读一次跑完的结果，讲稿从这次结果自己的文字拼出来，所以不调模型，同一份结果加同样的参数每次得到同一支片子。画面是一页 HTML 由无头 Chrome 逐条截图；声音是 Kokoro-82M；最后由 ffmpeg 编码。`--plan-only` 只写讲稿和画面，不截图、不配音。模型文件、浏览器、ffmpeg 的选项与每样产物：见 [docs/videos.md](docs/videos.md)。

本页顶部那支是 tsdown 最终那次 3.0 运行的：12 条讲稿、2 分 25 秒、2.98 MB，没调一次模型。

## 测试代码只建索引，不讲解

```sh
cbe generate /abs/repo --model MODEL --explain-tests   # 测试代码也讲
```

从 4.4 起，地图只讲正式代码。测试文件，以及 Rust 文件里 `#[cfg(test)]` 的部分，不交给模型，也不出现在任何一页。（分出 Rust 文件里的测试要有 Rust 解析器：安装 `codebase-explorer[languages]`。没装时，Rust 文件连同测试整份读。）程序把每个测试连到它碰到的代码：`cbe query` 用 `tested_by:` 行列出这些测试，`cbe find` 和 `cbe source` 照样能找到测试本身。只凭名字连上的可能连错，标着 `[name]`。

哪些算测试，是按路径和文件名判的，也可能判错。做计划时会打印跳过了几个文件，并在调模型之前写好 `docs/SKIPPED_TESTS.md`，逐个列出；`INDEX.md` 链到它。加 `--explain-tests` 就照常讲解，之后的更新沿用这个选择。想把讲过测试的旧图改成不讲，加 `--no-explain-tests`：在一份 4.3.0 代码生成的 pint 旧图（`explain-tests=on`，跳过 0 个测试文件）副本上，用 DeepSeek V4.1 Flash 实跑过并通过 `cbe host verify`（单仓单遍，[细节](docs/running.md#test-code)）。判法见 [docs/running.md](docs/running.md#test-code)。

**拿 CBE 和别的工具比。** 跳过测试是图方便的默认设置，不能当作工具之间公平比较的口径。对方讲解测试代码时，CBE 要加 `--explain-tests` 跑。每个 CBE 读数都标明 `explain-tests=on` 或 `explain-tests=off`，并写跳过了几个文件。

4.4.0（`explain-tests=off`）量过一次，每仓各跑 1 次，DeepSeek V4.1 Flash，与 4.2.1（`explain-tests=on`，跳过 0 个文件）在同样的提交上比；这是 CBE 和自己比，不是和别的工具比：首次建图的 token，tox 少 59%，pint 少 65%。这两个都是测试很多的 Python 仓（分别跳过 141 和 44 个测试文件）；walker 是 Rust 程序，那个提交里没有测试代码，没东西可跳过：128k 对 124k token。walker 后面一个同样没有测试的提交，首次建图跑了两次，分别用 173k 和 127k，可见单次运行能差这么多。只有测试占比大的仓才会明显省。只改测试的提交，两个 Python 仓的更新都没调模型；同样两个提交，4.2.1 用了 372k 和 207k token。这次没有评讲解的质量。

## 代码改了之后更新地图

```sh
cbe stale --repo /abs/repo                       # 哪些单元和页对不上了（不调模型）
cbe generate /abs/repo --model MODEL --base-url URL --api-key-env CBE_API_KEY --update /abs/old-run
cbe host plan . --update /abs/old-run            # 在编码 agent 里同样加这一项
```

`cbe stale` 拿每个符号的签名、函数体（忽略注释与空白）和对外调用与那次运行比，所以一个函数里改了只标这个函数、不标整个文件，文件挪了报“挪了”。运行带图时，它另外列出直接用到每个被改符号的地方；那是给你查看的，不算过时。`--update RUN` 从旧运行出发做新计划：一段讲解覆盖的每个符号源码文字都没变，就一字不改地保留；一个读取批次全没变就不调模型，部分变了就只问未保留的单元（改到的单元，含受改动组里未变的同组成员，以及新加的符号），只给它们的源码。旧的分组与总览也保留。新单元按规则并进已有的组（依次看它的类或文件、声明或测试、调用关系、目录），删掉的单元退出它的组，只重问这样碰到的组。上面的组，只有孩子的文字或名单变了才重问；总览只在顶层组变了时重问。增删的单元超过三分之一时，全部重新分组。页面先照旧图的切点切，所以保留下来的组还在原来那页、地址不变；只有涨过 token 预算 1.2 倍的那一页才会再切（新页仍以预算为限），那时页上的组可能换到另一页。历次运行的地址在多次更新后仍然有效：没了的页会指到接替它的页，搬走了符号的页会写明它现在在哪（`docs/symbol_moves.json`）。什么都没变的运行不调模型。

4.3.0（`explain-tests=on`，跳过 0 个文件）在 3 个仓（walker、tox、pint）上量过：每仓取上游连续 5 个真实提交，一个接一个更新，跑 1 次，DeepSeek V4.1 Flash；新旧两版从同一份地图出发。五次更新之后，没改过的生产代码符号还在原来页地址上的比例，三仓中位数是 97.1%（最低是 walker，75.4%），4.2.1 是 9.6%（最低是 walker，0%）。这 15 次更新用的 token 是 4.2.1 的 7.3%。这不说明新代码归组更准；这次也没有评讲解的质量。

4.3.0 之前（`explain-tests=on`，跳过 0 个文件）在 8 个仓上量过（Python、TypeScript、Go、Rust；改到 3—19 个源码文件、16—1,114 行，都是上游接下来真实的 1—2 个提交），DeepSeek V4.1 Flash，同一个提交各做一次更新、一次全量重生成：更新用的 token 中位数是全量的 0.217（输入含缓存读取加输出；按仓自助法 95% 区间 0.115—0.335），墙钟是全量的 0.486（95% 区间 0.354—0.583）。其中 3 个仓上，CodeWiki 2.0 也对同样的提交各更新了一次：CBE 用 42k、33k、81k token，CodeWiki 2.0 用 248k、1.59M、5.91M；三次单跑推不出普遍的倍数。更新后的运行全部过了 `cbe host verify`，diff 改到的单元全部重讲，96%—99.9% 的讲解原样带过来。同一提交全量生成两次，token 差 −8% 到 +13%，远小于省下的 78%。

## 可选：讲构建与接入的一页

```sh
cbe generate /abs/repo --model MODEL --base-url URL --api-key-env CBE_API_KEY --build-page
cbe host plan . --build-page        # 在编码 agent 里同样加这一项
```

CBE 讲的是源码，而怎样安装、构建、接进框架、升到下一个大版本，源码里很少写，写在 README、`docs/` 和构建清单里。`--build-page`（或在 API 配置文件里写 `"build_page": true`）多加一个模型任务：只读这些文件、不读源码，写出 `docs/BUILD.md`，`INDEX.md` 链到它。除 README 与 `docs/` 外，它也读没有这两样时承载构建知识的文件：子包清单、.NET 工程文件、打包与打包工具配置（`electron-builder.yml`、`rollup.config.js`、`Dockerfile`、`*.desktop`）、CI 与发布工作流、变更与迁移记录。页首的事实（包名、版本、入口、exports 子路径、命令、engines、脚本、peer 依赖、console script、extras、CMake 与 Make 目标、MSBuild 目标框架与包引用）由程序从它解析的清单里读（`package.json`、`composer.json`、`pyproject.toml`、`Cargo.toml`、`setup.cfg`、`go.mod`、`CMakeLists.txt`、`Makefile`、`*.csproj` 等 MSBuild 文件），每条写出自哪个键所在的行；它不解析的清单（`pom.xml`、`build.gradle(.kts)`、`Gemfile`、`setup.py`、`meson.build`）只读进任务输入，页上写明这些事实读自哪几份清单。模型写的每一点都引出处的文件与行号，引到没给它看的文件或行，程序就拒收。缺省最多读 48,000 token（`--build-page 60000` 另设上限）；页末列出读了哪些、跳过哪些。`cbe generate --resume --build-page` 在已有运行上只重做这一页。缺省关；不开时，一次运行读的和写的与以前完全一样。

下面是 3.0 时量的，那时缺省预算是 24,000 token、选文件的规则也更窄：在 Chart.js 上量过（源码同 3.0 重跑时的 `src/`，另加它的 README、`package.json`、`composer.json` 和 `docs/` 下的 Markdown；DeepSeek V4.1 Flash；跑 1 次；这一段里的 CBE 运行都是 `explain-tests=on`，跳过 0 个测试文件）：这个任务读了 13 份文件、占它 24,000 token 预算里的 23,967 token（README、两份清单和 10 份文档；另有 128 份候选的文档与配置没读，这与跳过测试文件无关），写了 7,275 token。它收到的提示是 24,591 token，多出的 624 是任务说明；这次读入占整次运行 325,137 提示 token 的 7.6%。它和讲解批次并行，这一次用了 65 秒。读入倍数 1.78，不开时是 1.67 和 1.68。用 CodeWikiBench（61 条 rubric，两位判官：DeepSeek V4.1 Flash 和 GLM 5.3 Flash；1 个仓、1 次运行）判，“开发与集成”一项从 0.27 升到 0.87：把这一页加到旧运行的页面上再判，和开着开关重跑一次，都是 0.87；同一项 DeepWiki 是 0.67 和 0.87。其中框架集成、版本迁移两条从 0 变 1，无障碍仍是 0：这一页不讲它。rubric 是照 Chart.js 自己的文档写的，而这一页正好读了这些文档，所以这个分说明这些话题讲到了，不说明这一页写得更好。预算是固定的，小仓上占比更大：24,000 token 是 cJSON 源码的 0.7 倍。

在 4 个仓上用 CodeWikiBench 判（Chart.js、graphrag、marktext、FluentValidation，生成前删掉了 README 和 `docs/`；生成模型 DeepSeek V4.1 Flash；CBE 各次运行都是 `explain-tests=on`，跳过 0 个测试文件），同一次 CBE 生成加上 4.0 的这一页、对不加构建页：一位判官（GLM 5.3 Flash）+2.85 [+0.46, +5.94] 分，另一位（MiMo v2.6 Flash）+1.30 [−2.12, +4.75] 分（满分 100）。我们跑前定的线是两位的下界都大于 0；有一位没过，所以加不加这一页分不出，缺省仍关。同一把尺上，旧的、读得更窄的那一页对不加：GLM 5.3 Flash −0.13 [−1.28, +0.84]，Mistral Large 4 +2.44 [−1.02, +6.17]。4.0 这一页补上的是构建类条目（marktext 的文件关联、Linux 打包格式、发布三条，两位判官都从 0 到 1）。新得分的 10 条回源码核：7 条讲对、2 条部分对、1 条讲错（FluentValidation 的 ASP.NET Core 集成程序集写错）。按同一张假设价表，这一页每仓约 0.008 美元。

## 4.1 的可选项：分节页、讲深、构建事实、`cbe ask`

```sh
cbe host render --run-dir RUN --pages sections            # 子组都装代码的组放成一页，一组一节
cbe generate /abs/repo --model MODEL --explain-depth      # 把关键单元重写，带值与条件
cbe generate /abs/repo --model MODEL --build-facts        # BUILD.md 由程序读事实，不调模型
cbe ask --run-dir RUN 问题里的词                           # 一次给出最可能的几处和它们的代码
```

**4.6.1 起弃用，下一版删除：** `--explain-depth`、`--build-facts`（改用 `--build-page`）、`cbe ask`（改用 `cbe query`；`cbe ask --list` 改用 `cbe find`）和 `--pages sections-checked`（改用 `--pages sections`）。`--pages wide` 与 `cbe host update-graph` 也一起删。它们现在照常能用，用到时在 stderr 打印一行提示；各自改用什么列在 [docs/reference.md](docs/reference.md#command-details)。

每一项都要你给了才开；不开时，拿 4.1 的运行与查找和 4.0.1 逐字节比过，只差两处：`--pages wide` 每次渲染写入的渲染时刻，以及用法报错里的子命令列表（数目见变更记录）。`--pages sections`（以及先跑 `cbe host name-check` 的 `sections-checked`）只改渲染时怎样切页。`--explain-depth` 是运行之后的加工，`generate --resume` 可以加到已有运行上，页的边界不变。`--build-facts`（试验）不调模型，从构建清单、CI 与变更记录里读事实写 `docs/BUILD.md`，与 `--build-page` 二选一。`cbe ask`（以及只列排序结果、不打代码的 `cbe ask --list`）是只读的查找；`cbe query` 现在也接受几个词，`cbe find` 的排序与 `cbe ask --list` 相同。细节见 [docs/reference.md](docs/reference.md)。

这几项都没进缺省，因为都没过量之前定的线；读数见[变更记录](CHANGELOG.md)，都是 `explain-tests=on`，跳过 0 个测试文件。简要说：在 CodeWikiBench 上（4 个仓、两位判官、满分 100），`--build-facts` 加上 4.4 已删掉的 `--page-briefs`，对不加的同一次运行是 +0.58 [−0.74, +1.91] 与 +3.53 [+0.92, +6.57]；同一批判官下对 CodeWiki 2.0 的差距从 −4.54 缩到 −2.48 [−4.22, −1.01]，缩小了、仍落后；这 4 个仓的生成花费是 1.16 倍（量过的 7 个仓合计 1.20 倍）。`--explain-depth` 与 `--pages sections` 和缺省分不出；`sections-checked` 比 `sections` 差；`cbe ask` 只在一组更大的改动里量过，那组改动没到它的 token 线。

## 4.2 的可选项：给人看的 HTML 站、按目录与文件分页

```sh
cbe site --run-dir RUN --out DIR                          # 从跑完的运行生成静态 HTML 站
cbe generate /abs/repo --model MODEL --groups files       # 页跟着目录与文件走，概述带出处
```

`cbe site` 从跑完的运行生成给人看的静态 HTML 站：不调模型，只往 `--out` 里写，给 agent 读的 Markdown 页不变。左栏是完整目录，右栏是这一页用到的页和用到它的页，调用、类型引用、import 分开计数。每个单元下面有一个收起的面板，列出谁用它、它用谁、哪些测试碰到它。两栏都能收起，浏览器记住你的选择；右栏缺省收起，竖屏或宽度不超过 760 px 时左栏也缺省收起。名字搜索覆盖页、单元、文件与 catalog 里的符号。

`--groups files` 让页跟着仓库自己的目录与文件走，不再让模型给单元分组：大目录是一节，大文件是一页、里面的类作小标题，文件之间只在跨过去的调用很少时才切开。之后模型给每页起名、写概述；一句话里的出处全都对得上才印出来。运行里有这种分节与分页时，`cbe site` 就用它。要你给了才开，`generate --resume --groups files` 可以把跑完的运行换过来。两项都不开时，运行、渲染与查找写出的字节和 4.1.1 相同，只差时钟与帮助文字（数目见变更记录）。在后续 11 仓 115 题（双读者）与 4 仓 320 句概述（20 句盲校）实测中（`explain-tests=on`，跳过 0 个测试文件），概述撑不住率相对基线的 95% 上界为 +5.625 个百分点（3.75% 对 1.875%），超过 +3 pp 门槛，因此 `--groups files` 维持缺省关。

## 成本

本节的 CBE 读数都是 `explain-tests=on`，跳过 0 个文件：它们来自 4.4 之前的版本，那时测试代码也讲。

**对 CodeWiki 2.0，同一模型、同一批仓。** 两边各走自己的 API 路，每仓用 DeepSeek V4.1 Flash 生成一次，每次调用都经一个计数代理。CBE 带 codegraph 图（在 4 个 CodeWikiBench 仓上另开 `--build-page`）。美元是名义值：两边按同一张假设价表折算（未命中输入每百万 token 0.28 美元、命中 0.028、输出 0.42），不是账单。

| 仓 | CBE：输入／输出 token，美元 | CodeWiki 2.0：输入／输出 token，美元 | 每仓墙钟，CBE／CodeWiki 2.0 |
|---|---|---|---|
| 8 个（beszel、docker-py、jsonargparse、pint、sanic、tox、tsdown、walker） | 3.15 M／1.43 M，1.47 | 276 M／5.44 M，17.63 | 4—25 分钟／38 分钟—3 小时 45 分 |
| 4 个（Chart.js、graphrag、marktext、FluentValidation；CBE 开 `--build-page`） | 2.34 M／1.33 M，1.18 | 217 M／4.06 M，13.37 | 12—22 分钟／1 小时 47 分—4 小时 18 分 |

CBE 读的输入 token 约为 CodeWiki 2.0 的 1/90；CodeWiki 2.0 的输入大多是缓存读取，价表按十分之一计，所以美元之比约 1/12。jsonargparse 重生成一次，CBE 的 token 变了 5%，CodeWiki 2.0 变了 21%。CBE 把每个源码文件只发给模型一次，只补问漏掉的部分。在那 4 个仓上 CodeWiki 2.0 调了 3,931 次模型，CBE 是 164 次；CodeWiki 2.0 的输入 token 约 90% 是缓存读取。1.18 美元含 `--build-page` 那一页（每仓调用 1 次，最多约占输出 token 的 2%）；与它对应的分数是比 CodeWiki 2.0 低 2.65 分，低 3.80 分的是同一次运行去掉那一页（见[效果怎样](#效果怎样)）。

**加上 RepoDoc，11 个仓。** 上面那 8 个仓加 geopandas、glance、seaborn；同一模型、同一张价表，每个工具每仓生成一次。CBE 是 4.0 的缺省设置、带 codegraph 图、不开 `--build-page`：

| 工具 | 模型调用数 | 输入／输出 token | 美元 |
|---|---:|---:|---:|
| CBE | 347 | 4.74 M／2.30 M | 2.24 |
| RepoDoc | 510 | 4.24 M／3.28 M | 2.52 |
| CodeWiki 2.0 | 7,493 | 344 M／7.02 M | 22.09 |

各只跑一次，2.24 对 2.52 我们不当成差别。RepoDoc 用的是提交 `f2b1a7e`，输出 token 上限调得比它的缺省高，在 jsonargparse 上改用它的分层聚类，因为用缺省设置在这些地方跑不下去。

**更早的读数（3.0）。** 下面是 API 路两次运行，`cbe generate` 配 DeepSeek V4.1 Flash，每仓各跑一次，不开复查：

| 读数 | tsdown（43 个文件，源码 38.7k token） | cJSON（4 个文件，源码 34.4k token） |
|---|---:|---:|
| 模型输入 token ÷ 源码 token（程序口径） | 1.61 | 1.51 |
| 模型读的源码 token ÷ 源码 token（源码只读一遍） | 1.00 | 1.00 |
| 页面 token ÷ 源码 token | 0.45 | 0.45 |
| 墙钟 | 239 秒 | 191 秒 |

这条路上模型只看到 CBE 发的东西，所以 `read_ratio` 就是全部输入。服务商回执（另一个分词器，第二种口径）把同两次运行算成源码的 1.68 与 1.60 倍。两次都跑完（`complete`），程序检查全过，嵌入源码 1.5 倍源码的上限一次没碰到。

对 2.3.0，flask 与 tsdown 在 OpenCode 上用 DeepSeek V4.1 Flash（两版同一模型，子代理用宿主缺省强度，都不建调用图）：

| 读数 | 2.3.0，flask / tsdown | 3.0.0.dev0，flask / tsdown |
|---|---|---|
| 墙钟，从计划到最后一次出页 | 2,765 秒 / 1,986 秒 | 888 秒 / 662 秒 |
| 子代理任务数 | 19 / 15 | 10 / 8 |
| 宿主记下的提示词 token（主会话 + 全部子代理） | 8.92 M / 4.80 M | 3.77 M / 2.78 M |
| 页面 token ÷ 源码 token | 0.59 / 0.75 | 0.37 / 0.47 |

3.0 那一列是最后一轮修复前的那一版；这套对比没有在最终版上重跑。它显示的是快约三倍、宿主侧提示词约少一半、页面约为源码的一半。四次运行的 `cbe host verify` 全过。提示词 token 把每轮的缓存读取重复计入，所以这张表内部的数可以比，不要和上面 API 那张比。

建调用图不调模型。更早的、到 170 万 token 仓的成本表和 2.3.0 的读数在 [docs/running.md](docs/running.md#what-a-run-costs-the-earlier-table) 与 [CHANGELOG.md](CHANGELOG.md)。

## 效果怎样

本节的 CBE 读数都是 `explain-tests=on`，跳过 0 个文件：它们来自 4.4 之前的版本，那时测试代码也讲。这里没有跳过测试的读数；口径见[拿 CBE 和别的工具比](#测试代码只建索引不讲解)。

**4.0：对 CodeWiki 2.0、对不给地图。** 两边生成都用 DeepSeek V4.1 Flash、同一批仓；每个比较都逐题成对，95% 区间来自按仓分层的 10,000 次自助抽样。区间跨 0 的，我们就说分不出。

- **读者答题：分数未证明差异，其中一个读者多读 22%。** 11 个仓 115 道题，每题由两家读者模型（Mistral Large 4 与 Qwen3.8 Flash，最多 20 次工具调用）各在新会话里答两遍；读者都能读源码，按臂另给 CBE 的页与命令、CodeWiki 2.0 的页，或 RepoDoc 的页；两家判官模型（GLM 5.3 Flash 与 MiMo v2.6 Flash）对照要点打分。

  | CBE 对 | 分数差，分值 0—1（Mistral；Qwen） | 读者输入 token，CBE ÷ 对方（Mistral；Qwen） |
  |---|---|---|
  | CodeWiki 2.0 | −0.019 [−0.040, +0.003]；+0.002 [−0.017, +0.021] | 0.97 [0.83, 1.10]；**1.22 [1.10, 1.35]** |
  | RepoDoc | +0.002 [−0.023, +0.028]；+0.007 [−0.014, +0.028] | 1.07 [0.96, 1.20]；**1.18 [1.08, 1.31]** |
  | 只给源码 | −0.017 [−0.038, +0.003]；−0.013 [−0.033, +0.006] | 1.09 [0.95, 1.24]；1.04 [0.93, 1.19] |

  未证明差异不等于“一样好”：跑前定的线是，两家读者的下界都高于 −0.03 才算“不比 CodeWiki 2.0 差”，旧 87 题与新 28 题各判一次，两组都没过。对 RepoDoc，87 题过了，28 题没过。
- **第一轮，其中 8 个仓的 87 道题**（SWE-QA-Pro 45 道、RepoProbe 26 道、为这次测试写的 16 道）：分数与 token 都未显示差异。CBE 减 CodeWiki 2.0：+0.010 [−0.030, +0.053] 与 −0.002 [−0.037, +0.031]；CBE 减只给源码：+0.020 [−0.017, +0.060] 与 +0.008 [−0.031, +0.045]；只给页、不给命令，减 CodeWiki 2.0：+0.019 [−0.015, +0.057] 与 −0.023 [−0.056, +0.011]；读者输入 token，CBE ÷ CodeWiki 2.0：0.98 [0.85, 1.14] 与 1.10 [0.93, 1.32]。一个可能的原因：不管给了什么，读者在 97%—100% 的会话里都打开了源码，页面只占它读进内容的一小块。第二轮把 `cbe find` 的输出缩短、在进门页写明“先用 `cbe` 定位、读切片”，结果没有变化。
- **CodeWikiBench：CBE 比 CodeWiki 2.0 低。** 在 Chart.js、graphrag、marktext、FluentValidation 上，两边输入都删掉 README 和 `docs/`，CBE 一边是没开 `--build-page` 的页，两位判官（GLM 5.3 Flash 与 Mistral Large 4），CBE 减 CodeWiki 2.0 为 −3.80 [−6.65, −1.37] 分（满分 100；两位判官各 −2.82 与 −4.78），大于判官重判的起伏（1.7）和重生成的起伏（0.75）。同一次运行带上 `--build-page` 那一页是 −2.65 [−5.23, −0.53]。丢的 rubric 条目多是构建、打包、发布、安装和集成，其次是 graphrag 的几种检索策略与提示词、FluentValidation 的异步与本地化。判官判为讲到的 20 条 CBE 条目回源码核，17 条讲对。
- **提交之后更新**花的 token 中位数是全量重生成的 0.217，见[代码改了之后更新地图](#代码改了之后更新地图)。更新过的地图是否比过期的地图答得更好，没有显示出来：26 道关于改动代码的题上，各臂都在 0.94—0.99，过期的页也一样，这把尺子分不开它们。
- **对 3.3.0：两个方向都量不出差别。** 同样 4 个 CodeWikiBench 仓（删掉 README 与 `docs/`；DeepSeek V4.1 Flash；判官 GLM 5.3 Flash 与 MiMo v2.6 Flash，0—100），4.0 减 3.3.0 两家判官平均 +2.23 [−0.80, +5.60]（GLM +2.11，MiMo +2.34）。3.3.0 用 Joern 建图（marktext 上 Joern 图失败，改为不带图），两边各生成一次。读者答题上，87 题 4.0 减 3.3.0 是 +0.016 [−0.022, +0.057]（Mistral Large 4）和 −0.005 [−0.043, +0.033]（Qwen 3.8 Flash）。

4.0 的读数不支持“回答比 CodeWiki 好”“不比 CodeWiki 差”或“读者更省 token”，这三句我们都不说。

**3.0 及更早。** 这里的数都是本机量的；本轮的表在 3.0 那次任务的记录里，更早的在 [`evaluation/tree/results/`](evaluation/tree/results/)。

- **树。** 上面两次 3.0 运行都没有空节点、没有重名的页面标题，两棵都 2 层，顶层各 6 组。层数不是目标：它由模型分出的组数决定，到八组以内为止。
- **找要改的函数。** 每仓 10 道真题（“某件事在哪儿做”），用 `cbe find`、`cbe query`、`cbe source` 就能答；同一模型下，2.3.0 与 3.0.0.dev0 各在一个干净会话里答一次（3.0 那次用的是最后一轮修复前的那一版）。命中：3.0 在 flask 答中 29 个里的 25 个、tsdown 27 个里的 27 个；2.3.0 是 23/29 与 25/27。3.0 的答案还顺带列出更多相关函数（45 对 32、43 对 34），所以命中更多、精度更低。读的 token：3.0 在 flask 上少一半，在 tsdown 上多 2.5 倍。两个仓方向相反，所以**两版在命中与 token 上都分不出高下**。纯文字页面量到的一个代价：3.0 的一份答案猜错了一个文件路径，一次 `cbe find` 就能改对。
- **2.3.0 的、本轮没重测。** 那轮在三个仓上测的树也没有空节点；抽样核对的调用标签与源码一致；每仓 30 个真实提交的问法没有显示“程序建的树”比普通目录列表更能找到要改的代码，只有在目录很平的仓里有收窄。这些读数与条件在 [evaluation/README.md](evaluation/README.md)。

我们不声称的：按功能聚合让 agent 定位更准；CBE 让 agent 的回答更好。上面的读数都没显示这两点。

## 调用图

不建图 CBE 也能用。建了图，读取批次会顺着调用和 import 分，分组任务能看到两组之间有多少条连接，页面依赖、`cbe query`（调用方、被调用方、类型、测试）和 `cbe stale` 的使用方清单也都来自它。讲解代码的任务拿不到图：每个任务只读自己那份源码。`cbe graph build` 写出 `--graph` 要的那个图文件。它按下面的顺序用找到的第一个后端：

| 后端 | 是什么 | 怎样装 | CBE 怎样找到它 |
|---|---|---|---|
| `codegraph`（缺省） | [colbymchenry/codegraph](https://github.com/colbymchenry/codegraph)，MIT。本地代码索引，解析内核用 Rust 写；CBE 读它的 SQLite 库。测过 1.6.7。 | `curl -fsSL https://raw.githubusercontent.com/colbymchenry/codegraph/main/install.sh \| sh`（macOS、Linux；自带运行时），或 `npm i -g @colbymchenry/codegraph`。CBE 只要它的命令行：不必跑 `codegraph install`，那一步是把它接进编码 agent。 | `--codegraph-bin PATH`，然后 `CBE_CODEGRAPH_BIN`，然后 `PATH` 上的 `codegraph`，然后 `~/.cache/cbe/tools/codegraph/bin/codegraph` |
| `cbm` | [DeusData/codebase-memory-mcp](https://github.com/DeusData/codebase-memory-mcp)，MIT。单个静态二进制。测过 0.13.0。 | `curl -fsSL https://raw.githubusercontent.com/DeusData/codebase-memory-mcp/main/install.sh \| bash -s -- --skip-config`（装到 `~/.local/bin`；`--skip-config` 让它不去改你的编码 agent 配置），或从它 GitHub releases 页下载发行包。 | `--cbm-bin PATH`，然后 `CBE_CBM_BIN`，然后 `PATH` 上的 `codebase-memory-mcp`，然后 `~/.cache/cbe/tools/cbm/codebase-memory-mcp` |
| `ast` | CBE 内置：用 CBE 已装的 tree-sitter 语法建一张小图。不用下载。 | 不用装。 | 总是可用 |

`cbe graph setup --check` 什么都不下载：它列出找到的后端和版本，codegraph 与 cbm 都没找到时退出码为 2。`cbe graph build --backend codegraph`（或 `cbm`、`ast`）指定一个后端，找不到就报错；缺省的 `auto` 顺着上表往下退，退到 `ast` 时在图的 diagnostics 里记 `fallback_backend_used`，建图和用这张图做计划时各在 stderr 上打一行提醒。

**装了 pyright 时，Python 的图更准。** pyright 的语言服务器按类型认名字，订正后端给的边。找得到 `pyright-langserver`、要问的名字不超过 10 万处时，`cbe graph build` 自己会问它（`--overlay auto`），满 180 秒就放弃；没跑成时在标准错误写一行原因，照写后端的图。`--overlay pyright` 不管多大都跑，`--no-overlay` 关掉。它只支持 Linux 和 macOS（在 Linux 上测过），不支持 Windows；要 Node.js 和 `npm install -g pyright`，对仓库只读。在 flask、pint、tox 三仓、不装项目依赖时，人工标出的 168 条跨文件引用，只用 codegraph 1.6.7 找到 0.482（精度 0.988），加 pyright 1.1.414 找到 0.970（精度 1.000）；标注者一人，抽了 48 个函数。“哪些测试覆盖这个符号”的漏连：tox 199→4、pint 406→287、flask 43→16；误连：tox 111→10、pint 59→61、flask 19→21。耗时约 8 秒，每千处名字再加 1 秒。讲解或回答会不会因此变好，没有测过（[细节](docs/reference.md#pyright-for-python)）。

三个后端在一个小 Python 仓上（`responses`，4 个源码文件；按边的种类数）：

| 后端 | 调用 | import | 包含 | 引用 | 继承 | 建图用时 |
|---|---:|---:|---:|---:|---:|---:|
| codegraph 1.6.7 | 531 | 11 | 329 | 52 | 3 | 1.3 秒 |
| codebase-memory-mcp 0.12.1 | 150 | 0 | 45 | 123 | 7 | 5.0 秒 |
| `ast`（内置） | 221 | 1 | 0 | 0 | 0 | 0.5 秒 |

`ast` 退路按名字把调用连到仓内同名的声明，import 只认写出来的模块或路径（Python 的 import、JavaScript 与 TypeScript 的 `from` 和 `require`、C 与 C++ 的 `#include`）；它没有包含、引用、继承边。能装 codegraph 就装。

要知道的几点：

- **codegraph 会往你的仓里写东西。** 它把索引放在仓根的 `.codegraph/`（自带 `.gitignore`）；`--full` 删掉重建。CBE 运行它时关掉遥测（`CODEGRAPH_TELEMETRY=0`、`DO_NOT_TRACK=1`），只传一份精简的环境变量。codebase-memory-mcp 的索引放在仓外的 `~/.cache/cbe/cbm-cache`。
- **图里每条边都是后端连上了的。** 连不到仓内目标的调用直接不记，不标成“未解析”，所以没有边不等于没有调用。三个后端都不导出控制流和数据流。
- **语言。** `cbe languages` 只对下面我们核过的语言报 `call_graph: works`、后端 `codegraph`，codegraph 语言清单里其余的语言报 `untested`。我们用 codegraph 在真实仓上建过、没有 diagnostics 的语言是 Python、JavaScript、TypeScript、Go、Rust 和 C#（13 个仓），另有 cJSON 的 4 个 C 文件（[docs/reference.md](docs/reference.md#worked-example-cjson-step-by-step) 的工作示例）。C++、Java、Ruby、PHP、Kotlin、Swift 和 TSX 我们还没在真实仓上用 codegraph 核过。

不管用哪个图后端，每种语言的解析和切块都照常。默认安装加两个 extras 带 13 种语言的 tree-sitter 语法。图命令和选项的细节：[docs/reference.md](docs/reference.md#code-graph-backends)。代码图是什么、CBE 用哪些、为什么：[docs/code-graphs.zh-CN.md](docs/code-graphs.zh-CN.md)。

## 已知限制

- **没有证据表明地图让回答更好或更省读取 token。** 对 CodeWiki 2.0、RepoDoc 和只给源码，115 道题未显示读者得分有差异；两家读者里有一家用 CBE 时比用 CodeWiki 2.0 多读 22% 的输入 token（见[效果怎样](#效果怎样)）。在 CodeWikiBench 上 CBE 比 CodeWiki 2.0 低 3.8 分（开 `--build-page` 低 2.65 分），缺的多是构建、打包和安装。这一条里的 CBE 读数都是 `explain-tests=on`，跳过 0 个测试文件。4.2.x 后续实测确认了这些边界：在 3 个大仓 45 题（django、matplotlib、logstash，严格祖先地图）定位对照中，结果判不了且未降低读取 token；在 11 仓 115 题 4k 定额对照中，85 道留出题判不了，扣缓存输入 token 为只读源码的 1.22 倍、中位墙钟时长增 +40.2%；在 8 仓 64 题逐字节同单元走树消融中，`w_dir=0` 对缺省 `w_dir=0.5` 为 4 胜 4 负（5 个留出仓 −1.67 个百分点，判不了），故保留缺省 `w_dir=0.5`。
- **尚无真人读者实测。** 上述所有评测读数均来自模型读者，面向人的可读性与上手效率尚未做真人开发者测试。
- **没测过的。** Codex 与 dsh 只验过安装 skill；Devin 没端到端测过；C++、Java、Ruby、PHP、Kotlin、Swift 和 TSX 的代码图没在真实仓上系统核过。
- **宿主路会把源码读两遍。** 在编码 agent 里，子代理为了写讲解自己读源码文件，CBE 只数自己发的提示词；上面 1.61 与 1.51 是 API 路的读数（`explain-tests=on`，跳过 0 个测试文件，这里说的 3.0 与 2.3.0 宿主运行也是）。3.0 的宿主运行因此没有 `source_read_tokens`。那边诚实的数是宿主记的提示词总量，它比 2.3.0 少一半。
- **关掉思考对讲解质量的影响没测。** CBE 让子代理用宿主能开的最低思考强度写讲解，宿主允许就关掉思考；分层与总览两类任务给宿主的低档。开思考时讲解质量怎样，我们没有 A/B 读数。
- **`cbe source` 与 `cbe query` 读的是工作区。** 它们打印文件此刻的内容，靠重新解析找到符号；代码在那次运行之后改过的话，讲解可能还在讲旧代码（`cbe stale` 列出哪些）。它们要仓库在磁盘上：发布的示例只有在你用 `--repo` 指向那个仓的 checkout 时才打印源码；`cbe query --docs-only` 只读目录。
- 图的边来自 codegraph、codebase-memory-mcp 或内置的小退路，不来自编译器。经动态派发、反射或回调的调用可能缺；后端连不上的调用直接不记，也不标。
- C 与 C++ 文件不做预处理。宏多的头文件会被切成粗块，宏可能被当成函数名。
- 讲解由模型写。`cbe host verify` 通过只说明结构与引用自洽，不说明讲解正确。要对着源码核讲解（`cbe source`）。
- `docs/BUILD.md`（`--build-page`）照文档写，文档可能比代码旧。程序只核引到的文件与行号存在，不核这几行是否真说了这一点；页上写的命令 CBE 也不替你跑。
- `--update` 在符号源码文字不变时保留它的讲解，即使它调用的代码改了；改了的单元之上的分组会重问，没改的调用方的讲解不重写。
- `cbe video` 要无头 Chrome、Kokoro-82M 模型与 voices 文件、ffmpeg。讲稿是从地图文字拼的，不是改写的，所以行文好坏取决于地图本身。

## 看它直接讲 Flask 源码

https://github.com/user-attachments/assets/87b5b1c1-452e-48e0-af29-2e520391093a

<p align="center">2 分钟直讲 Flask 源码，由这份讲解生成：从 <code>wsgi_app</code> 到响应的完整请求链路、两个上下文与 <code>current_app</code>/<code>request</code> 代理、蓝图和配置。画面上每一行都是讲解所引行号处的 Flask 真实源码（详见 <a href="docs/videos.md">docs/videos.md</a>）。</p>

## 示例与文档

- 在线 v4.2.2 示例（`codegraph 1.6.7`，交互地图＋`cbe site` 两栏折叠阅读站）：[Flask 地图](https://zlxdengtianhei.github.io/codebase-explorer/?data=flask)／[Flask 阅读站](https://zlxdengtianhei.github.io/codebase-explorer/reader/flask/) · [cJSON 地图](https://zlxdengtianhei.github.io/codebase-explorer/?data=cjson)／[cJSON 阅读站](https://zlxdengtianhei.github.io/codebase-explorer/reader/cjson/)。
- 仓内 `examples/` 下 7 份 v2.2 冻结回归归档：[flask](examples/flask/docs/INDEX.md)、[cJSON](examples/cjson/)、[fmt](examples/fmt/)、[gson](examples/gson/)、[ruby_llm](examples/ruby_llm/)、[tsdown](examples/tsdown/)、[polyglot](examples/polyglot/)。每个示例的 README 写明由哪个 CBE 提交生成。它们都由更早的版本、用 4.0 已不再用的 Joern 图生成，所以它们的 `RUN.md` 和边 ID（`cpg:...`）与 4.0 的运行不同；`find` 与 `query` 照常能读。
- [docs/reference.md](docs/reference.md)：安装选项、语言、图后端、`find`、`query`、`source`、具名声明的覆盖。
- [docs/running.md](docs/running.md)：宿主路与 API 路、运行目录、续跑与核验、成本细节、排查。
- [docs/videos.md](docs/videos.md)：有哪些片子，`cbe video` 怎样做一支。
- [evaluation/README.md](evaluation/README.md) 与 [CHANGELOG.md](CHANGELOG.md)。

## 开发与许可

```sh
uv sync --python 3.13 --group dev
uv run pytest -q
```

要真分析器的测试需要先配好那个分析器。产品许可是 [MIT](LICENSE)；外部分析器与语法包各用自己的许可。
