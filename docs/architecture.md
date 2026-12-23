# Oria 的推荐架构

[项目首页](../README.md) · [安装与模型配置](installation.md) · [数据集恢复与验收](dataset-releases.md)

Oria 为一段对话保存多次选择的上下文。以「给这台主机换一张显卡」为例，系统需要知道用户指哪份配置、能动哪些配件、还剩多少预算。下面按这些信息经过的模块介绍代码。

![从界面到推荐领域与存储的职责划分](assets/architecture.svg)

## 一条消息如何变成一项任务

1. **定位任务。** [FastAPI](../app/main.py) 接收消息，[路由服务](../app/application/services/turn_routing.py) 判断是新需求、修改已有任务，还是单纯咨询。遇到影响选型的歧义时先澄清。
2. **记录限制。** [任务与预算](../app/infrastructure/persistence/multitask.py) 关联会话、需求修订与结果。采购预算和模型调用费用分开，明确锁定的配件优先于软偏好。
3. **安排执行。** [Worker](../app/worker.py) 从持久任务中领取工作。主控可以调用查询工具，复杂问题可按需分派给[只读专家](../app/application/agents/expert_runtime.py)。每次调用都要通过[工具校验](../app/application/agents/harness.py)，检查参数、权限与执行阶段。前端通过 SSE 收取公开进度，按保存的版本读取结果。

| 模块 | 实现 | 主要职责 |
| --- | --- | --- |
| 交互与接口 | [React、TypeScript](../frontend/src/) · [FastAPI](../app/presentation/) | 对话、配置卡、换件、版本比较和原文回查 |
| 对话执行 | [AgentScope、ReAct](../app/application/agents/) | 澄清意图、选工具、审阅预览与解释结果 |
| 硬件计算 | [Python、OR-Tools CP-SAT](../app/domain/build_optimizer.py) | 在候选范围内满足硬限制，再比较组合 |
| 数据与历史 | [PostgreSQL、SQLAlchemy](../app/infrastructure/persistence/) · [Alembic](../migrations/) | 商品、报价、来源、需求和已保存版本 |
| 检索与运行 | [BM25、Qdrant](../app/infrastructure/retrieval/) · [Redis](../compose.yaml) | 按关键词或向量找候选，使用 Redis 缓存和唤醒任务 |

## 商品与知识检索

输入型号时要找到正确的商品，询问安装方法时要找到适用于该型号的资料。商品和知识片段分别建立索引，检索结果还需要回查来源。

![从目录与厂商文档到关键词召回、可选向量检索和原文引用](assets/retrieval.svg)

- **查配件。** [商品检索](../app/domain/product_retrieval.py)处理型号和属性。[候选生成](../app/infrastructure/persistence/build_candidates.py)把本次装机需求、规格、数量及价格放在一起。芯片名相同的显卡也可能有不同长度和显存。
- **查资料。** [知识检索](../app/application/services/knowledge_search.py)按可用通道召回片段，混合检索时按名次融合（加权 RRF），再按配置选择是否精排。用户可以从命中的[证据位置](../app/domain/evidence_locator.py)返回原文。
- **版本差异。** 体验版只有精选商品目录。完整版带知识文档和两套预计算向量，默认使用结构化与词法检索。为新问题生成向量、调用精排服务需另行[配置在线检索](installation.md#完整版可选的在线检索)。

## 整机求解与手动换件

对话配机时，[求解服务](../app/application/services/build_optimizer.py)读取候选快照。求解器同时考虑装配与购买数量、预算、已有件、锁定项和硬件约束。沿用旧硬盘时，新购成本可以是零，但硬盘仍占用插槽并参与供电检查。

![主机对话配机的求解与复核流程](assets/recommendation.svg)

[独立终检](../app/domain/build_finalization.py)重新计算数量与金额，调用[兼容规则](../app/domain/compatibility.py)和[功耗检查](../app/domain/power.py)。已知硬冲突不能靠提高预算解决。无法核实的必要条件保留在方案中，阅读提示不会把它们变成已验证结论。

[模型写入工具](../app/application/agents/write_tools.py)只能选取实际预览过的候选。[保存服务](../app/infrastructure/persistence/build_optimizer.py)再次核对需求、配件、价格与候选指纹。若关键条件发生变化，就需要重新核对方案。

**手动换件无需重新求解整机。** 在[更换弹窗](../frontend/src/ReplacementDialog.tsx)中选定准确商品，[换件服务](../app/application/services/result_actions.py)保留其余配件并直接调用终检。用户确认后才写入新版本，全程无需对话模型。可跟着[显卡升级案例](../README.md#试一次改配)复现。

## 扩展一个品类

[任务结构](../app/domain/multitask_contracts.py)可以按任务组织需求和预算。除了主机、耳机、音箱、显示器和客制化键盘，代码还为其他数码产品保留了 `general_digital` 分类。当前[体验版](../scripts/demo/seed.py)和[初始能力登记](../migrations/versions/20261101_0010_multitask.py)只对主机 DIY 开放完整推荐。

新品类可以复用会话、预算、偏好、检索和版本机制。每个品类都需要自己的商品数据、选购规则、展示方式和验收用例。比如，显示器要核对分辨率、刷新率和输出接口。如果将来支持鼠标，就需要结合手掌大小和握法，比较不同鼠标的尺寸、外形和重量。

## 开发与验证

先用[快速启动](../README.md#快速启动)跑通一个体验版。安装顺序见 [Compose 配置](../compose.demo.yaml)，商品来自[体验目录](../scripts/demo/catalog.json)，示例由[初始化脚本](../scripts/demo/seed.py)在本地生成。两版的启动和停止命令见[安装指南](installation.md)。

开发后端需要 Python 3.11–3.13 和 uv。在仓库根目录执行以下命令，可运行体验目录和数据包相关的离线测试。

```sh
uv sync --frozen --extra agent
uv run --frozen --extra agent pytest tests/test_local_quickstart.py tests/test_dataset_install.py tests/test_dataset_pack.py tests/test_dataset_restore.py
```

前端开发可参考[构建镜像](../frontend/Dockerfile)中的 Node.js 版本。在仓库根目录执行以下命令检查类型并构建。

```sh
cd frontend
npm ci
npm run build
```

[报告问题](https://github.com/SouvenirAa/oria/issues)时，请附上体验版或完整版、操作系统、复现步骤、预期和实际结果。涉及兼容性时请写明准确型号及使用条件。请先从截图与日志中移除凭据和个人信息。
