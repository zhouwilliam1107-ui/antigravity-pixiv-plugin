# Pixiv Plugin for Antigravity

专为 **Google Antigravity** 打造的 Pixiv 插画检索与原图下载插件。只需在对话中输入 `/pixiv`，即可按真实收藏数排行搜图、拉取榜单或画师作品，并自动归档原图到本地。

## 核心特性

- **高收藏优先（`top` 模式）**：自动汇聚 `100000users入り`～`500users入り` 与热门精选池，按作品真实 `bookmark_count` 从高到低排序抓取。
- **默认排除 AI 作品**：所有搜图、榜单与画师抓取命令默认开启 `--ai exclude`，同时拦截 Pixiv 官方 AI 标记（`aiType == 2`）以及 `AI生成`、`AIイラスト`、`NovelAI`、`StableDiffusion`、`Midjourney`、`nijijourney` 等常见 AI 标签（如需包含可手动传 `--ai include`）。
- **默认单人插画 / 可选 CP 群像**：`top` 模式默认过滤漫画合集与常见多人标签，专注高质量单人插画；搜索双人/CP/群像时可通过 `--group` 放行。
- **作品直下与画师拉取**：支持作品 ID、`pixiv.net/artworks/<id>` 链接、画师 ID、`pixiv.net/users/<uid>` 链接，自动下载单图或多 P 原图（缺失时自动回退高清图）。
- **排行榜拉取**：支持 `daily`、`weekly`、`monthly`、`rookie`、`original`、`male`、`female` 等榜单及历史日期查询。
- **智能目录归档**：默认保存至 `~/Desktop/Pixiv/<主题或角色名>/`，自动复用已有中文主题目录，避免重复建文件夹。
- **安全凭据管理**：公开作品、榜单与常规搜图**免登录即可使用**；如需访问 R-18 或登录专属内容，可将浏览器 `PHPSESSID` 安全存入 macOS Keychain（绝不以明文出现在命令行或仓库中）。

## 安装方式

将本仓库克隆或复制到 Antigravity 插件目录即可启用：

```bash
git clone https://github.com/zhouwilliam1107-ui/antigravity-pixiv-plugin.git ~/.gemini/config/plugins/pixiv
```

> 依赖要求：Python 3.10+ 与 `requests` 库（`pip3 install requests`）。

## 快速上手

在 Antigravity 对话中直接使用 `/pixiv`：

- `/pixiv 初音未来` —— 默认按收藏数从高到低抓取单人高赞原图
- `/pixiv 安达与岛村` —— 抓取双人/CP 主题高收藏插画
- `/pixiv 152629484` —— 直接下载指定作品（含多 P 原图）
- `/pixiv rank daily --limit 10` —— 拉取 Pixiv 日榜前 10
- `/pixiv user 123456 --limit 5` —— 拉取指定画师最新 5 部作品

也可在终端直接调用底层脚本：

```bash
python3 ~/.gemini/config/plugins/pixiv/skills/pixiv/scripts/pixiv_fetch.py top "初音ミク" --limit 5 --out ~/Desktop/Pixiv/初音未来 --json
```

## 目录结构

```text
.
├── plugin.json                        # Antigravity 插件元信息
├── README.md                          # 插件说明文档
├── assets/
│   └── logo.svg                       # 插件图标
└── skills/
    └── pixiv/
        ├── SKILL.md                   # /pixiv 技能指令与偏好规则
        └── scripts/
            └── pixiv_fetch.py         # 核心抓取与下载脚本
```

## 登录态配置（可选）

仅在需要抓取 R-18（`--mode r18`）或私密/登录态内容时配置：

```bash
python3 ~/.gemini/config/plugins/pixiv/skills/pixiv/scripts/pixiv_fetch.py auth set
```

按提示输入浏览器中的 `PHPSESSID` 即可安全写入 macOS Keychain。
