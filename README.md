# Oria · AI 数码选购助手

> 「八千块配台游戏主机，再帮我挑套外设。」<br>
> 「那这八千块，也包括外设吗？」<br>
> 「外设另算。」

Oria 从你的使用场景、预算和已有设备出发，帮你挑选合适的数码产品。想保留显卡，把硬盘容量翻倍？接着说就行，Oria 会核对兼容性，算出新方案要多花多少钱。

**《一张书桌，两套配置》 · 产品概念片 · 1 分 20 秒**　[下载 1080p 原片](https://github.com/SouvenirAa/oria/releases/download/film-v3/Oria-One-Desk-Two-Builds-1080p.mp4)

https://github.com/user-attachments/assets/3aeb8d84-1c69-4b1d-9bd1-3ecfdb9f444b

白天剪片，晚上打游戏，1.2 米的书桌上怎么摆下显示器和音箱？从 RTX 5070 升级到 RTX 5070 Ti，为什么还得换机箱？**当前开源版已开放主机 DIY**，可以亲手[试试片中的改配](#试一次改配)，对比两套方案的配件和差价。

[快速启动](#快速启动) · [模型与密钥](#接入自己的模型) · [试一次改配](#试一次改配) · [完整数据集](#完整数据集) · [常见问题](#常见问题) · [代码导读](#代码导读)

## 一台主机，边聊边配

| 你可以这样说 | Oria 会怎么做 |
| --- | --- |
| 「平时剪视频，偶尔玩游戏，预算 8,000 元。」 | 梳理用途和预算，追问影响选型的条件，在预算内给出配件清单、参考总价和选择理由。 |
| 「我有一块旧固态，能继续用吗？」 | 核对型号、接口和主板插槽。旧盘不计入新购金额，但会占用接口并计入功耗。 |
| 「这张显卡装得进机箱吗？」 | 把显卡长度和机箱限长放在一起比较。遇到需要核实的安装条件，会列出具体待确认项。 |
| 「显卡留下，其他地方再省五百。」 | 锁定显卡，重新计算其余配件。保存新版本后，随时可以回看上一版，比较价格和配件变化。 |

### 一份方案是怎样算出来的

大模型负责理解你的描述、追问和解释。商品目录提供价格与规格，知识库用于回查厂商手册和兼容清单。后端用兼容规则与 **OR-Tools CP-SAT** 求解整套组合，保存前重新核对最新需求、配件和价格。

体验版的安钛克 AX61 ELITE 机箱允许安装最长 **320 mm** 的显卡。原配的映众 RTX 5070 长 250 mm，能装下。换成 332 mm 的索泰 RTX 5070 Ti 就超出了 **12 mm**。试试下面的[改配示例](#试一次改配)，看看放开机箱限制后，系统会保留哪些配件。

## 快速启动

准备好运行 Linux 容器的 Docker Desktop，或 Docker Engine 和支持 `docker compose up --wait` 的 Compose 插件。第一次构建需要联网下载镜像和依赖。本机无需另装 Python、Node.js、PostgreSQL 或向量数据库。

先克隆仓库，进入项目根目录。

```sh
git clone https://github.com/SouvenirAa/oria.git
cd oria
```

两种安装共用启动脚本，各自保存配置和数据库。**安装和导入数据都无需 API Key**。想对话配机，接入一个对话模型即可。完整版若要同时启用向量召回和精排，还需配置 [Embedding 和 Rerank](#完整版可选的在线检索)。

| 安装方式 | Windows PowerShell | macOS / Linux | 本机入口 |
| --- | --- | --- | --- |
| 体验版 · 56 款配件和 RTX 50 系配机示例 | `.\start.ps1` | `sh start.sh` | [5181](http://127.0.0.1:5181/) |
| 完整版 · 29,762 款配件、知识库和两套向量索引 | `.\start.ps1 -Full` | `sh start.sh full` | [5182](http://127.0.0.1:5182/) |

完整版需要 Docker Compose 2.24.4 或更新版本，使用 [dataset-v1](https://github.com/SouvenirAa/oria/releases/tag/dataset-v1) 数据包。使用 ZIP 源码、Fork 或本机分卷，请看[完整数据集](#完整数据集)。

### 快速体验

**Windows · PowerShell**

```powershell
.\start.ps1
```

**macOS / Linux**

```sh
sh start.sh
```

终端显示 `Oria is ready` 后，打开 **[http://127.0.0.1:5181](http://127.0.0.1:5181/)**。在侧栏选择「体验示例 · 11000 元 RTX 5070 游戏主机」，查看配置清单、价格和需要核实的条件。安装过程不调用外部模型。

体验库从完整数据集精选 **8 类 56 款配件**，包括 Ryzen 9000 系处理器、B850 / X870 / X870E 主板和 9 款 RTX 50 系显卡。型号、规格、配图和**完整库记录的历史参考报价**随源码提供，保留了报价来源和采集时间。部分型号共用系列配图，购买前请核实具体版本、兼容性和当前售价。

商品检索支持型号精确匹配、结构化筛选和 BM25。体验版不含厂商手册索引，无需配置 Embedding、精排或 Langfuse。

已有体验库更新代码后，重新运行启动命令即可添加新版示例。旧方案保留在历史记录中，旧的虚构型号退出选配目录。请在新的 RTX 5070 示例中尝试改配。

## 完整数据集

首次启动完整版时，安装器优先从 [GitHub Releases](https://github.com/SouvenirAa/oria/releases/tag/dataset-v1) 下载四个 ZIP，共约 **4.68 GiB**。下载失败或校验不通过时自动尝试[魔搭数据集](https://modelscope.cn/datasets/souvenirA/oria-dataset)。两个来源使用相同的[文件清单与 SHA-256](scripts/dataset/manifest.json)，只需下载一份。建议 Docker 存储位置预留至少 20 GiB 空间。

校验通过后，安装器创建独立 PostgreSQL 数据库并导入 46 张表的业务数据，恢复商品图片、687 份知识文档和 19,553 个知识片段，向 Qdrant 写入 49,315 个已有向量。首次安装耗时取决于网速和磁盘速度，可另开终端运行 `docker logs -f oria-full-init-1` 查看进度。

终端显示就绪后访问 [完整版](http://127.0.0.1:5182/)，可以直接[查询 Ryzen 5 8500G](http://127.0.0.1:5182/api/v1/products/resolve?query=Ryzen%205%208500G)。首次安装只有本机账户，没有预置对话。可以在[就绪接口](http://127.0.0.1:5182/api/health/ready)查看 `status` 和已发布的知识索引。价格来自历史快照，含估价。

**下载 ZIP 源码后可直接启动**。脚本优先识别 Git 的 `origin`，未识别到 GitHub 仓库时使用 `SouvenirAa/oria`。如果使用 Fork，可将下方的 `OWNER/REPO` 换为发布了同一套分卷的仓库。

```powershell
.\start.ps1 -Full -Repository OWNER/REPO
```

```sh
ORIA_DATASET_REPO=OWNER/REPO sh start.sh full
```

**已有本机分卷时**，把四个 ZIP 放进同一目录，保留原文件名，无需解压。以下命令从本机读取数据，构建镜像仍可能联网。

```powershell
.\start.ps1 -Full -DatasetDir 'D:\Downloads\dataset-v1'
```

```sh
ORIA_DATASET_DIR="$HOME/Downloads/dataset-v1" sh start.sh full
```

下载中断可重跑原命令。校验失败时按日志重新获取对应分卷。安装成功后再用 `.\start.ps1 -Full` 或 `sh start.sh full` 启动，无需保留本机 ZIP 或重复下载。停止用 `.\start.ps1 -Full -Stop` 或 `sh start.sh full stop`。遇到数据库已存在其他数据或版本不一致时，安装器会停止，保留原有数据。

## 接入自己的模型

**安装版本决定本机有哪些数据，模型配置决定可以使用哪些在线能力。** 完整版只填 DeepSeek Key 就能对话配机，此时检索使用结构化条件和 BM25 关键词匹配。

| 想体验什么 | 适用版本 | 需要配置什么 |
| --- | --- | --- |
| 浏览商品、核对规格，体验版还可查看预置方案 | 体验版、完整版 | 无需 Key |
| 对话、澄清需求、生成和修改配置 | 体验版、完整版 | DeepSeek Key 或一个兼容的对话模型 |
| 对话配机，同时启用向量召回和多语言精排 | 完整版 | 对话模型、Embedding、Rerank 三项服务的密钥，并开启在线检索 |

模型请求会发送至所选服务商，验证接口和后续聊天可能产生费用。一次配机对话可能包含多次请求。

### 对话配机 · 使用 DeepSeek

首次启动时脚本会自动创建配置文件并生成独立的数据库密码、访问令牌和加密密钥。**无需手动复制模板**，空模板会缺少这些凭据。

| 版本 | 查看变量说明 | 在本机编辑 |
| --- | --- | --- |
| 体验版 | [体验版模板](deploy/.env.demo.example) | `deploy/.env.demo` |
| 完整版 | [完整版模板](deploy/.env.full.example) | `deploy/.env.full` |

1. 先按[快速启动](#快速启动)运行一次对应版本，再打开上表右栏的本机文件。
2. 两版共用相同的变量名。找到第一行 `ORIA_DEMO_DEEPSEEK_KEY=`，在等号后填入自己的 Key，其余行保留。
3. 保存后再次运行上面的启动命令，刷新网页，在输入框旁确认已选中 `deepseek-flash`。

使用 [DeepSeek 开放平台](https://platform.deepseek.com/) 的 API Key。脚本固定使用官方接口。启动检查只验证本地配置是否加载，密钥是否有效、余额是否充足要以实际调用为准。

### 对话配机 · 在网页里添加其他兼容模型

1. 点击输入框旁的模型名称，选择 **模型管理 → 添加模型 → 自定义接入**。
2. 输入网关名称、服务地址和 Key。地址需为公网 HTTPS 地址，使用默认 443 端口，例如 `https://provider.example/v1`。系统会追加 `/chat/completions`。
3. 选择或填入实际 API 模型 ID，核对上下文窗口和回复预留，点击「连接并添加」。模型需支持 OpenAI Chat Completions 兼容的流式输出、JSON 响应和工具调用。
4. 连接验证通过后，回到输入框旁的模型菜单，选择新模型即可对话，无需重启。

网页添加的密钥由后端加密保存。请将对应的 `deploy/.env.demo` 或 `deploy/.env.full` 与本机数据卷一起妥善保管，重建此文件会导致旧数据库密码与模型加密密钥不匹配。请勿提交、分享该文件或粘贴完整的 Compose 配置输出。

### 完整版可选的在线检索

完整数据包已包含商品和知识片段的向量。检索时，Embedding 模型还需把**新问题**转换成同一向量空间里的查询向量，Rerank 模型再根据问题和候选原文重新排序。这两项在线调用默认关闭。

使用 DeepSeek 的用户可打开 `deploy/.env.full`，找到并修改下面四行。**保留文件里的数据库密码、访问令牌和加密密钥**。如果已经在网页里连接了其他对话模型，第一行可以留空。

```dotenv
ORIA_DEMO_DEEPSEEK_KEY=你的DeepSeek密钥
ORIA_FULL_RETRIEVAL_CALLS=1
ORIA_FULL_EMBEDDING_KEY=你的查询向量服务密钥
ORIA_FULL_RERANK_KEY=你的精排服务密钥
```

- `ORIA_FULL_EMBEDDING_KEY` 对应 `maas.qianwenaiapi.com` 上的 `qwen3.7-text-embedding`，1024 维。
- `ORIA_FULL_RERANK_KEY` 对应 `dashscope.aliyuncs.com` 上的 `qwen3-rerank`。两项均与聊天密钥分开。

保存后重新运行 `.\start.ps1 -Full` 或 `sh start.sh full`。请确认每个密钥适用于对应的服务地址和模型。在线检索会产生相应的服务费用。

## 试一次改配

接好对话模型后，可以直接打开预置方案，也可以新建对话，先发送以下需求。

> 预算 11000 元，配一台游戏主机。至少 32 GB 内存、1 TB 固态硬盘和 12 GB 显存。请按目录参考价生成并保存一套方案。

在同一会话里，先试试只换显卡。

> 整机预算提高到 14000 元，显卡换成 RTX 5070 Ti 16GB，其他配件全部保留。

体验目录中的三款 RTX 5070 Ti 分别长 332、340、357 mm，原机箱均装不下。保留原机箱时没有可行方案。接着放开机箱限制。

> 允许一起换机箱，其他六件保持不变。按刚才的预算保存新版本。

这次用体验库的参考报价测试，求解器保存了以下两个版本。可在版本对比里核对变更和待确认的安装条件。

| 配置 | 显卡 | 机箱 | 整机参考总价 |
| --- | --- | --- | ---: |
| 首次配机 | 映众 RTX 5070 12GB，250 mm | 安钛克 AX61 ELITE，限长 320 mm | 10,825 元 |
| 允许换机箱后 | 索泰 RTX 5070 Ti 16GB，332 mm | 美商海盗船 FRAME 4000D，限长 430 mm | 13,705 元 |

两版的处理器、主板、内存、固态硬盘、电源和散热器保持不变。增加的 2,880 元中，显卡占 2,450 元，机箱占 430 元。

## 启动脚本做了什么

```mermaid
flowchart LR
    UI[浏览器] -->|127.0.0.1| Web[Nginx + React]
    Web -->|HTTP / SSE| API[FastAPI]
    API --> PG[(PostgreSQL)]
    API --> Redis[(Redis)]
    Redis -->|唤醒| Worker[Worker]
    Worker --> PG
    API -->|意图路由| LLM[用户配置的模型]
    Worker -->|ReAct 主控| LLM
    Worker --> Tools[工具校验与商品检索]
    Tools --> Solver[兼容规则与 CP-SAT]
    Solver -->|终检与版本保存| PG
```

脚本以 `oria-demo` 为独立 Compose 项目，生成本地凭据，启动 PostgreSQL、Redis 和 Qdrant，执行 Alembic 迁移。初始化程序写入演示目录、求解策略和本地账户，用实际求解器生成示例。API 就绪后启动 Worker 和前端代理。Qdrant 在体验版中随基础服务启动，未载入正式索引。

数据库和业务文件保存在该项目自己的 Docker 命名卷里。重复运行同一启动命令会复用已有数据。体验版使用本机单用户自动登录，访问入口仅绑定回环地址，适合个人电脑，请勿将此入口代理到公网。

### 体验版停止和恢复

| 操作 | Windows PowerShell | macOS / Linux |
| --- | --- | --- |
| 停止并保留数据 | `.\start.ps1 -Stop` | `sh start.sh stop` |
| 恢复或更新配置 | `.\start.ps1` | `sh start.sh` |

## 常见问题

**启动时提示 Docker 无法连接**

先启动 Docker Desktop，等 `docker info` 能显示服务端信息后重试。若构建时下载失败，检查 Docker Hub、PyPI 和 npm 的网络连通性。

**5181 端口已被占用**

在 PowerShell 执行 `$env:ORIA_DEMO_PORT = '5183'` 后再运行 `.\start.ps1`。macOS / Linux 执行 `ORIA_DEMO_PORT=5183 sh start.sh`。访问终端最后打印的地址。

**页面能打开，但模型显示不可用**

先按上面的说明接入模型。体验版不会读取开发用的根目录 `.env` 或历史验收用的 `deploy/.env.m8`。修改本机配置文件后重新执行启动命令，网页添加模型后需手动选中。

**怎样确认服务和数据是否正常**

打开 [就绪检查](http://127.0.0.1:5181/api/health/ready)，应看到 `status` 为 `ready`、`components.scope` 为 `demo_catalog_only`。如更改了端口，请替换地址中的 5181。可以在项目根目录检查服务和最近的启动日志。

```sh
docker compose -p oria-demo --env-file deploy/.env.demo -f compose.yaml -f compose.demo.yaml ps -a
docker compose -p oria-demo --env-file deploy/.env.demo -f compose.yaml -f compose.demo.yaml logs --tail 50 init api worker
```

`init` 是一次性任务，成功退出时状态为 `Exited (0)`。排查问题时优先查看最早报错的服务，分享日志前请隐去个人信息和密钥。

## 代码导读

| 想了解什么 | 从这里开始 |
| --- | --- |
| 本地数据库、样例和启动顺序 | [Compose 配置](compose.demo.yaml) · [初始化](scripts/demo/seed.py) · [配件目录](scripts/demo/catalog.json) |
| 对话接入、任务执行与流式反馈 | [FastAPI](app/main.py) · [Worker](app/worker.py) · [前端](frontend/src/) |
| Agent 如何调用工具、派发只读专家 | [Agent 运行逻辑](app/application/agents/) · [工具校验](app/application/agents/harness.py) |
| 预算、锁件、兼容性和最终保存 | [候选筛选](app/infrastructure/persistence/build_candidates.py) · [CP-SAT](app/domain/build_optimizer.py) · [事务保存](app/infrastructure/persistence/build_optimizer.py) |
| 完整版数据恢复与验收 | [部署和验收](docs/dataset-releases.md) · [安装器](scripts/dataset/install.py) · [数据库与向量恢复](scripts/dataset/restore.py) |

历史文档中的 M7 和 M8 是项目的集成和验收阶段。新用户只需使用根目录启动脚本，无需依次执行两个阶段。

## 发布与许可

自有代码使用 [MIT 许可证](LICENSE)。数据来源、改动和适用条款见[数据说明](DATA-NOTICE.md)。维护者请阅读[如何准备与发布数据集](docs/dataset-releases.md)。
