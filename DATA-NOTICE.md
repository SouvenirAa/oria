# Oria 完整运行数据集 · dataset-v1

供 Oria 主机 DIY 本机安装使用。下载同一版本的四个 ZIP，保留原文件名，无需手工解压。使用配套源码的 `start.ps1 -Full` 或 `sh start.sh full` 安装。代码内的 `scripts/dataset/manifest.json` 提供每个分卷的长度、SHA-256 和各表及索引的预期数量。

本版基于 2026-11-06 的运行快照，包含 29,762 款配件、商品图、参考价和估价、硬件规格、性能数据、687 份知识文档、19,553 个知识片段，以及商品和知识的预计算向量。价格仅供研究与演示。已合入供体修正、时间修正和相关运行证据。数据库来源路径改为相对路径，保留历史证据文件的原始字节。

## 体验版精选目录

`scripts/demo/catalog.json` 从 dataset-v1 选取 56 款配件，保留商品 ID、OpenDB 原始标识、类型化规格及配图来源。配套的 `images/` 按内容去重，部分容量或外观版本共用系列配图。每款配件沿用对应的 `product_reference_prices` 历史参考报价，包含来源链接、采集时间、匹配方式和证据。金额以人民币分为单位，不代表当前成交价。下列来源与许可说明同样适用于体验版的对应数据。

## 来源与许可

- 商品目录部分来自 [BuildCores OpenDB](https://github.com/buildcores/buildcores-open-db/tree/0d030c3031b87cd19584aa773edcc5f7b530fc00)，快照 `0d030c3031b87cd19584aa773edcc5f7b530fc00`。按 [CC BY-NC-SA 4.0](https://creativecommons.org/licenses/by-nc-sa/4.0/) 保留署名、非商业性使用与相同方式共享条件。Oria 对目录做了标识映射、字段规范化和关联整理，适用该许可的改编部分沿用同一许可。请参阅[上游声明](https://github.com/buildcores/buildcores-open-db/blob/main/NOTICE.md)。
- 产品照片、商标、硬件手册、支持列表、网页和第三方价格及性能资料等按各自来源的许可或使用条件处理。原始来源与证据随对应记录保留。仓库的 MIT 许可适用于 Oria 自有代码和随附文档，不向这些第三方资料授予额外权利。
