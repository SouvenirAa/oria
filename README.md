![Oria · 下一件数码，我们一起选。桌上摆着主机、显示器、音箱、键盘与耳机。](docs/assets/banner.png)

<h1 align="center">Oria · AI 数码选购助手</h1>

<p align="center">
  <a href="#快速启动"><strong>快速启动</strong></a>　·　<a href="#实机体验">实机体验</a>　·　<a href="#试一次改配">试一次改配</a>　·　<a href="#系统架构">系统架构</a>　·　<a href="#完整数据集">数据与知识库</a>　·　<a href="#品类路线图">品类路线图</a>　·　<a href="docs/installation.md">安装指南</a>
</p>

Oria 是一款面向多品类的开源数码选购助手，**目前支持主机 DIY**。告诉它你的用途、预算和想保留的旧件。它会核对兼容性和供电，列出新购清单，算清每次改配的差价。

**《一张书桌，两套配置》** · 1 分 20 秒 · [下载 1080p 原片](https://github.com/SouvenirAa/oria/releases/download/film-v3/Oria-One-Desk-Two-Builds-1080p.mp4)

https://github.com/user-attachments/assets/3aeb8d84-1c69-4b1d-9bd1-3ecfdb9f444b

概念片中的显示器、音箱和键盘展示了未来的选购场景。**从 RTX 5070 升级到 5070 Ti** 这段现在就能在[体验版](#快速启动)复现，手动换件无需 API Key。

## 实机体验

> 预算 11,000 元，配一台游戏主机。至少 32 GB 内存、1 TB 固态硬盘和 12 GB 显存。

体验版首次启动时，本地求解器用这条需求生成一份八件配置。打开「查看配置」就能逐件检查型号、数量、参考价和安装前需要确认的事项。点击截图可查看高清原图。

[![体验版对话中的配置卡片，八件配件合计 10,825 元](docs/assets/screenshots/chat.jpg)](docs/assets/screenshots/chat.jpg)

| 查看配置 | 试换一张显卡 |
| :--- | :--- |
| [![配件清单、报价、锁定和更换按钮](docs/assets/screenshots/build.jpg)](docs/assets/screenshots/build.jpg) | [![可手动选择配件或请助手挑选](docs/assets/screenshots/replacement.jpg)](docs/assets/screenshots/replacement.jpg) [![只换显卡的价格预览，存在明确冲突时无法采用](docs/assets/screenshots/conflict.jpg)](docs/assets/screenshots/conflict.jpg) |
| 点型号查规格，点锁形按钮保留配件。 | 先看差价和检查结果，再决定是否采用。 |

### 一台主机，边聊边配

| 你接着说 | Oria 怎么处理 |
| --- | --- |
| 「我有一块旧固态，能继续用吗？」 | 核对型号、接口和插槽。沿用的硬盘不计入新购金额，仍要占用插槽并计入功耗。 |
| 「显卡留下，其他地方再省五百。」 | 保留锁定的显卡，在新预算内重选其余配件。条件无法同时满足时说明限制。 |
| 「主机放在书桌旁，晚上剪片时希望风扇安静些。」 | 你可以把静音要求存成[主机偏好](docs/assets/screenshots/preferences.jpg)，以后按适用范围参考，随时能修改或暂停。 |

## 试一次改配

### 只差 12 毫米，为什么不能只换显卡？

原机箱安钛克 AX61 ELITE 的显卡限长是 **320 mm**。体验目录里的三款 RTX 5070 Ti 分别长 332、340、357 mm。即使把预算提高到 14,000 元，最短的一张也装不进原机箱。

![同一比例的显卡长度对比。原卡余量 70 mm，新卡在旧机箱中超出 12 mm，换用 FRAME 4000D 后余量 98 mm。](docs/assets/compatibility.svg)

允许更换机箱后，选用限长 430 mm 的美商海盗船 FRAME 4000D。处理器、主板、内存、固态硬盘、电源和散热器的型号及价格都保留。

| 项目 | 初始方案 | 升级方案 | 差价 |
| --- | --- | --- | ---: |
| 显卡 | 映众 RTX 5070 12GB · ¥5,549 | 索泰 RTX 5070 Ti 16GB · ¥7,999 | +¥2,450 |
| 机箱 | AX61 ELITE · ¥169 | FRAME 4000D · ¥599 | +¥430 |
| 其余六件 | ¥5,107 | ¥5,107 | ¥0 |
| **整机参考价** | **¥10,825** | **¥13,705** | **+¥2,880** |

[![比较版本 1 与版本 3，参考总价从 10,825 元变为 13,705 元，差额 2,880 元](docs/assets/screenshots/comparison.jpg)](docs/assets/screenshots/comparison.jpg)

手动改配每次换一件。版本 2 只换了机箱，版本 3 再换显卡。以上金额来自体验目录的历史参考报价，购买前请核实具体型号、安装条件和当前售价。

<details>
<summary><strong>无需 Key，跟着截图手动改配</strong></summary>

1. [启动体验版](#快速启动)，在侧栏打开「体验示例 · 11000 元 RTX 5070 游戏主机」，点击「查看配置」。
2. 在 GPU 行点击「更换配件」→「自己选择配件」，选择带有 `Zotac GAMING AMP Extreme INFINITY` 的 RTX 5070 Ti，点击「选择并核对」。看到[冲突提示](docs/assets/screenshots/conflict.jpg)后返回配置。
3. 在 PCCase 行选择 `Corsair FRAME 4000D`。此时总价 11,255 元，超过原预算 255 元。在「新预算」中填入 `14000`，点击「按新预算核对」。阅读并保留待确认事项，确认采用。

   [![先换机箱，整机超出预算 255 元，可按新预算核对](docs/assets/screenshots/budget.jpg)](docs/assets/screenshots/budget.jpg)

4. 打开刚生成的版本 2，按同样方式换成第 2 步的显卡。保存后打开版本 3 的「比较版本」，选择版本 1 和版本 3，核对差额。

「变更配件」可能包含型号与价格相同的条目。对照两侧明细，这次只有显卡和机箱换了型号。

[查看显卡档案](docs/assets/screenshots/gpu-ti.jpg) · [查看机箱档案](docs/assets/screenshots/case-new.jpg) · [查看升级后的配置](docs/assets/screenshots/upgraded.jpg)

</details>

<details>
<summary><strong>接入对话模型，让助手改配</strong></summary>

[接好模型](#接入自己的模型)后打开预置方案，在同一会话依次发送下面两条消息。

> 整机预算提高到 14000 元，显卡换成 RTX 5070 Ti 16GB，其他配件全部保留。

> 允许一起换机箱，其他六件保持不变。按刚才的预算保存新版本。

也可以[新建对话从第一步开始](docs/installation.md#试一次改配)。模型、目录和初始配置不同，候选方案也可能不同。

</details>

## 系统架构

**模型负责理解、追问与解释，程序负责计算和校验。** 对话里说的「沿用旧硬盘」「只换显卡」会变成求解时需要满足的条件。保存前，后端再次核对需求版本、锁定项和报价。

![Oria 分层架构。React 与 FastAPI 负责交互，Agent 和 Worker 编排工具，主机 DIY 使用独立的硬件规则，其他品类可按需扩展。](docs/assets/architecture.svg)

### 一份方案是怎样算出来的

![主机对话推荐流程，从澄清需求、检索、CP-SAT 求解、独立终检到模型审阅与版本保存](docs/assets/recommendation.svg)

整机求解使用 **OR-Tools CP-SAT**。约束只对本次候选和已知条件成立。明确不兼容的组合会被排除，仍待核实的 BIOS、接口或安装要求会留在配置中。

[架构与技术选型](docs/architecture.md) · [检索与原文依据](docs/architecture.md#商品与知识检索) · [代码导读](#代码导读)

## 完整数据集

[dataset-v1](https://github.com/SouvenirAa/oria/releases/tag/dataset-v1) 来自 2026 年 11 月 6 日的运行快照，包含商品规格、配图、性能数据、历史参考价及估价。

| 硬件商品 | 知识文档 | 知识片段 | 预计算向量 |
| ---: | ---: | ---: | ---: |
| **29,762** | **687** | **19,553** | **49,315** |

完整版可以回查厂商资料。例如，问「DDR5 内存能插在 DDR4 主板上吗？」时，可以从回答打开引用，核对厂商对插槽和电气兼容性的说明。

<details>
<summary>查看知识问答与原文回查截图</summary>

| 带来源的回答 | 打开 Micron 引用 |
| --- | --- |
| ![DDR5 和 DDR4 兼容性问答及三条资料来源](docs/assets/screenshots/knowledge-answer.png) | ![Micron DDR5 常见问题的原文引用与查看原件入口](docs/assets/screenshots/knowledge-source.png) |

这两张截图来自此前已加载知识库的集成测试。体验版只带精选配件目录。

</details>

[下载与导入数据](docs/installation.md#完整数据集) · [文件清单与校验值](scripts/dataset/manifest.json) · [来源及使用条款](DATA-NOTICE.md)

## 品类路线图

> 「八千块配台游戏主机，再帮我挑套外设。」<br>
> 「这八千块，也包括外设吗？」<br>
> 「外设另算。」

Oria 的目标是让你在同一段对话里选购不同品类的数码产品。比如，主机和外设可以各设预算，也可以共用一笔预算。

| 品类 | 选购时关注什么 | 进展 |
| --- | --- | --- |
| 主机 DIY | 新购与升级、整机兼容、供电和预算优化 | **已开放** |
| 显示器 | 尺寸、分辨率、刷新率与输出接口 | 规划中 |
| 耳机 | 佩戴、连接、降噪和使用场景 | 规划中 |
| 音箱 | 桌面空间、输入接口、功放与摆位 | 规划中 |
| 客制化键盘 | 配列、轴座、键帽和装配结构 | 规划中 |
| 更多数码产品 | 以鼠标为例，考虑手掌大小、握法和重量偏好 | 可能扩展 |

## 快速启动

准备好能运行 Linux 容器的 Docker Desktop，或 Docker Engine 和支持 `docker compose up --wait` 的 Compose 插件。首次构建需要联网。

```sh
git clone https://github.com/SouvenirAa/oria.git
cd oria
```

**体验版 · [打开 5181](http://127.0.0.1:5181/)**

- Windows PowerShell　`.\start.ps1`
- macOS / Linux　`sh start.sh`

首次体验推荐这个版本。内含 8 类 56 款配件。看到 `Oria is ready` 后打开入口，即可用预置方案[试一次改配](#试一次改配)。

**完整版 · [打开 5182](http://127.0.0.1:5182/)**

- Windows PowerShell　`.\start.ps1 -Full`
- macOS / Linux　`sh start.sh full`

包含完整目录与知识库，无预置对话。需要 Compose 2.24.4 或以上，首次下载约 4.68 GiB，建议预留 20 GiB。

### 接入自己的模型

安装和浏览无需 Key。对话配机可通过启动脚本创建的配置文件接入 DeepSeek，或在网页的「模型管理」里添加兼容模型。请求会发送给所选服务商，验证和对话可能产生费用。[查看接入步骤](docs/installation.md#接入自己的模型)

### 完整版可选的在线检索

只接入对话模型时，系统使用结构化检索和 BM25 关键词匹配。需要向量召回和多语言精排时，再[配置 Embedding 与 Rerank](docs/installation.md#完整版可选的在线检索)。这两项服务默认关闭。

### 常见问题

两版都使用本机单用户入口，请勿代理到公网。请保留启动脚本生成的配置文件，切勿分享或提交其中的密钥。

[停止与恢复](docs/installation.md#体验版停止和恢复) · [离线分卷与 Fork](docs/installation.md#完整数据集) · [端口、模型和日志排查](docs/installation.md#常见问题)

## 代码导读

| 想了解什么 | 从这里开始 |
| --- | --- |
| 如何从消息建立任务、管理预算 | [对话路由](app/domain/turn_routing.py) · [多任务与预算](app/infrastructure/persistence/multitask.py) |
| Agent 如何调用工具 | [主控与专家](app/application/agents/) · [工具校验](app/application/agents/harness.py) · [候选审阅](app/application/agents/write_tools.py) |
| 一套配置如何算出、复核和保存 | [候选筛选](app/infrastructure/persistence/build_candidates.py) · [整机求解](app/domain/build_optimizer.py) · [终检](app/domain/build_finalization.py) · [事务保存](app/infrastructure/persistence/build_optimizer.py) |
| 界面如何手动换件 | [配件选择](frontend/src/ReplacementDialog.tsx) · [预览与采用](app/application/services/result_actions.py) · [版本比较](frontend/src/VersionPanels.tsx) |
| 如何参与开发 | [运行与验证](docs/architecture.md#开发与验证) · [反馈问题](https://github.com/SouvenirAa/oria/issues) · [数据集发布](docs/dataset-releases.md) |

## 发布与许可

Oria 自有代码采用 [MIT 许可证](LICENSE)。感谢 [BuildCores OpenDB](https://github.com/buildcores/buildcores-open-db) 及相关资料提供者。第三方数据、图片和文档按[各自的许可与使用条款](DATA-NOTICE.md)使用。
