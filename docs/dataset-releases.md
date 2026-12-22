# 完整运行数据集如何发布

日常安装只需看 [README 的完整版说明](../README.md#完整数据集)。这里供发布维护者使用。普通安装无需原始数据库、数据准备脚本、GitHub CLI 或模型 Key。

## 版本对应关系

源码内的 [manifest.json](../scripts/dataset/manifest.json) 固定版本 `dataset-v1`、四个 ZIP 的名称、大小、SHA-256、表行数和索引配置。Git 中只提交这份清单、安装脚本、迁移、策略与文档等源文件。四个分卷同时放在 [GitHub Releases](https://github.com/SouvenirAa/oria/releases/tag/dataset-v1) 和[魔搭](https://modelscope.cn/datasets/souvenirA/oria-dataset)，保留各自的文件名，不需要拼接。GitHub [单附件要求小于 2 GiB](https://docs.github.com/en/repositories/releasing-projects-on-github/about-releases)，打包脚本每个分卷最多 1.5 GiB。

维护者在魔搭数据集根目录上传与 Release 相同的四个 ZIP、清单与数据声明，核对大小及 SHA-256，给该版本打上与清单一致的标签。两端均需验证匿名下载。安装器先尝试 GitHub，出现网络错误或校验失败时切换来源，后续分卷优先沿用上次成功的来源。本机分卷模式只读本地文件。

| 部分 | 本版内容 |
| --- | --- |
| PostgreSQL | 46 张公共业务表、693,899 行。29,762 个商品、参考价及估价、配件规格、跑分、字典和知识数据等 |
| Qdrant | 商品 29,762 点、知识片段 19,553 点，两个独立的 1024 维向量集合 |
| 运行资源 | 28,602 个去重文件，包括 27,768 个媒体资源、知识原件、策略及必要的运行依赖 |
| 安装时另建 | 本机用户、执行池、当前求解策略与安装记录。保留快照的历史策略版本 |

发布范围是运行所需的公共数据，不包含账户、私人对话、偏好、模型密钥、调用账单、开发环境数据库或整套采集及实验目录。维护者应保留[来源说明](../DATA-NOTICE.md)。三份受校验保护的历史证据保留了原项目的 Windows 目录名，运行时不依赖该目录。

## 已有分卷时

在项目根目录操作。以下示例假设六个发布文件位于仓库外的 `../output/oria-releases/dataset-v1`。四个 ZIP 和清单必须与源码内清单匹配。第六个附件使用当前仓库的 `DATA-NOTICE.md`。

1. 用 Python 3.11 或更新版本离线校验。该命令只读取文件，不会登录或上传。

   ```sh
   python -m scripts.dataset.publish ../output/oria-releases/dataset-v1
   ```

2. 先按 README 的本机分卷方式在新的 Docker 项目上验收。确认首页、CPU 型号、知识原文、图片与求解可以读取数据。第二次启动应跳过导入。自动安装只用于空库，已有安装无法替代空库验收。

3. 将对应版本的代码、许可、来源说明与清单提交并推送到目标仓库。检查待提交清单，排除本机凭据、项目数据卷及数据压缩包。确认目标仓库、分发范围和附件后，维护者可以在装有 [GitHub CLI](https://cli.github.com/manual/gh_release_create) 且已登录的主机运行下方命令。**带 `--draft` 会实际上传附件到 GitHub 并创建草稿**，将 `OWNER/REPO` 替换为自己的仓库。脚本使用当前 HEAD 对应的提交，不会推送代码。

   ```sh
   python -m scripts.dataset.publish ../output/oria-releases/dataset-v1 --draft OWNER/REPO
   ```

4. 在 GitHub 的 Releases 确认 tag 是 `dataset-v1`，目标提交与源码一致，草稿有四个 ZIP、`manifest.json` 与 `DATA-NOTICE.md`，并保留数据说明。核对后点 **Publish release**。也可以在 GitHub 页面手动创建相同的 Release。草稿、私有仓库均不能被本安装器匿名下载。

5. 公开后用全新机器或没有 `oria-full` 卷的 Docker 环境克隆仓库，运行 `sh start.sh full` 或 `.\start.ps1 -Full`。查看 `docker logs -f oria-full-init-1`。下载地址遵循 `https://github.com/OWNER/REPO/releases/download/dataset-v1/分卷文件名`，安装器按源码清单校验，并在成功后清理自己的下载副本，不删除用户提供的本地文件。

## 验收本机安装

在安装电脑打开[CPU 目录前三项](http://127.0.0.1:5182/api/v1/products?category=CPU&limit=3)、[指定处理器查询](http://127.0.0.1:5182/api/v1/products/resolve?query=Ryzen%205%208500G) 和[知识原文](http://127.0.0.1:5182/api/v1/knowledge/3a82d200-5d5f-5865-b185-93a02054ff9a/content)。前两项返回 JSON，最后一项打开对应 PDF。它们均无需模型密钥。若改变了端口，请替换链接中的 5182。

本版自动安装使用独立的 `oria-full` 项目。启动前先读 `compose.yaml` 提供的三个依赖服务，再复用 `compose.demo.yaml` 的本地访问和服务配置，最后由 `compose.full.yaml` 替换初始化命令与数据库连接。完整版不会写入任何演示商品。安装检查完成后才启动 API、Worker 和前端。

## 需要从原始快照重新制包时

仅维护者的原始工作区具备完整输入。使用项目锁定的依赖，从 M8 冻结快照和同批的运行补充、供体修正、时间修正、关联证据重新生成，输出目录要求为空。普通用户直接下载已生成的分卷。

```sh
uv run --frozen python -m scripts.dataset.pack --output ../output/oria-releases/rebuilt/dataset-v1
python -m scripts.dataset.publish ../output/oria-releases/rebuilt/dataset-v1
```

[打包程序](../scripts/dataset/pack.py) 校验各输入文件、套用批准的修正，按导入依赖次序写入公共表。新版本应使用新的 tag、重新核对输入指纹、生成配套清单并重新做空库验收。请勿覆盖已发布版本下同名的分卷。安装器不进行跨版本数据升级。

## 异常与恢复

- **下载失败**。检查原仓库的公开 Release 和代理。重跑原命令会复用已验证文件，服务支持范围请求时从断点继续。仍无法访问时，在另一台机器下载四个 ZIP 并改用本机分卷安装。
- **导入阶段中断**。PostgreSQL 业务数据和安装记录在同一事务中提交。再次执行相同命令，安装器验证已解包的文件和已写入的向量，只补齐缺失项。如果已有内容不同则报错，避免覆盖。文件、向量与 PostgreSQL 分别存储，无法跨三个系统一起回滚。
- **已装版本不匹配**。保留原卷和 `deploy/.env.full`，切回配套源码检查。启动脚本不会清空旧库。请勿把开发、验收或生产数据卷挂载到 `oria-full`。
- **检索缺少在线服务**。未配置查询向量或精排时仍可使用结构化与词法检索。就绪探针不验证第三方密钥，诊断方式见 [README](../README.md#完整版可选的在线检索)。
