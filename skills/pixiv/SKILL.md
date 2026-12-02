---
name: pixiv
description: >-
  Search, inspect, and download Pixiv illustrations, multi-page artworks, rankings,
  and artist galleries to a local directory. Triggered by the /pixiv slash command
  or whenever the user asks to fetch, search, or download images from Pixiv.
---

# Pixiv 图片拉取技能 (`/pixiv`)

使用内置脚本 [pixiv_fetch.py](./scripts/pixiv_fetch.py) 从 Pixiv 拉取作品原图、排行榜、画师作品或按关键词搜图。

脚本路径：
`~/.gemini/config/plugins/pixiv/skills/pixiv/scripts/pixiv_fetch.py`

## 1. 解析用户意图并映射命令

始终附带 `--json` 调用脚本，便于精确解析下载文件路径和元信息。默认保存根目录为 `~/Desktop/Pixiv`（若用户指定了其他目录，传入 `--out <dir>`）。

### 核心偏好与目录归档规则（重要）

- **默认收藏量高的优先**：除非用户明确要求“最新 / 按时间排序 / 指定作品 ID 或画师”，否则所有 `/pixiv <人物或主题>` 搜图一律**默认使用 `top` 子命令**（自动汇聚 `100000`～`500users入り` 与热门精选池，并按作品详情中的真实 `bookmark_count` 从高到低排序抓取，默认排除 AI 图）。搜二次元角色时优先使用该角色在 Pixiv 上最标准的日文原名标签，但保存目录仍用中文常用名。
- **同一人物/主题统一放同一个文件夹**：直接归档到 `~/Desktop/Pixiv/<人物或主题名>/` 下（例如 `~/Desktop/Pixiv/初音未来`），不要额外套 `search/` 层级，也**不要**因为排序/筛选条件不同（如“收藏Top10”、“高收藏”、“最新”）或中/日文译名不同而拆分成多个文件夹。
- 每次下载前，先检查 `~/Desktop/Pixiv/` 下是否已存在对应人物/主题的文件夹；如果已存在，必须复用该目录（通过 `--out ~/Desktop/Pixiv/<已有文件夹名>` 传入）。
- **默认只抓单人图**：除非用户在需求里明确写出需要多人/双人/CP/群像/合照，否则一律只抓**单人插画**（`top` 子命令已默认开启单人模式，自动排除漫画合集与常见多人/群像标签，且调用时应配合 `--exclude-tags` 排除同作品其他主要角色标签）。仅当用户明确要多人/CP 图时，才传入 `--group` 放行。

| 用户输入示例 | 执行命令 |
| :--- | :--- |
| `/pixiv <角色名>`（默认收藏量最高 + 仅单人） | `python3 ~/.gemini/config/plugins/pixiv/skills/pixiv/scripts/pixiv_fetch.py top "<日文标准标签>" --limit 10 --exclude-tags "<同作其他主要角色>" --out ~/Desktop/Pixiv/<中文名> --json` |
| `/pixiv <CP或双人/多人主题> 10张`（用户明确要求多人） | `... top "<CP标准标签>" --group --limit 10 --out ~/Desktop/Pixiv/<CP中文名> --json` |
| `/pixiv 152629484` 或贴作品 URL | `... fetch <id_or_url> --json` |
| `/pixiv 152629484 只下前3张` | `... fetch 152629484 --max-pages 3 --json` |
| `/pixiv 最新 <关键词> 5张`（明确要按时间） | `... search "<关键词>" --order date_d --limit 5 --out ~/Desktop/Pixiv/<目录名> --json` |
| `/pixiv rank` / `/pixiv 日榜 前10` | `... rank daily --limit 10 --json` |
| `/pixiv rank weekly --date 20261125` | `... rank weekly --date 20261125 --limit 5 --json` |
| `/pixiv user 123456` 或贴画师 URL | `... user <uid_or_url> --limit 5 --json` |
| 只搜不下载（先看列表） | 任意 `top` / `search` / `rank` / `user` 子命令加 `--no-download` |
| 查看/配置登录 Cookie | `... auth status --json`（切勿在命令行参数中直接传入明文 `PHPSESSID`，应引导用户在终端通过标准输入写入 Keychain） |

### 常用参数速查

- `--out <dir>`：覆盖输出目录（默认 `~/Desktop/Pixiv`，也会读取环境变量 `PIXIV_OUTPUT_DIR`）。
- `--limit <N>`：`search` / `rank` / `user` 拉取的作品数量（默认 `5`）。
- `--max-pages <N>`：每个作品最多下载的页数。`fetch` 单作品默认为 `0`（下载全部页）；`search` / `rank` / `user` 批量模式默认为 `1`（仅下每部作品封面页，避免长篇漫画刷屏；用户要求全部时传 `0`）。
- `--quality original|regular|small`：画质选择，默认 `original`（原图，缺失时自动回退 `regular`）。
- `--mode safe|r18|all`：`search` 过滤模式，默认 `safe`（仅全年龄）。`r18` 需要先通过 Keychain 配置已登录且开启 R-18 权限的 `PHPSESSID`。
- `--ai exclude|include`：是否排除 AI 生成作品（`aiType == 2` 及常见 AI 绘图标签），默认 `exclude`（仅当明确需要看 AI 图时传 `--ai include`）。
- `--min-users <N>`：`search` 时自动附加 `<N>users入り` 标签（如 `1000`、`5000`、`10000`）以筛选高收藏作品。
- `--overwrite`：覆盖已存在的同名文件（默认跳过已下载文件）。
- `--proxy <url>`：手动指定代理（默认自动继承环境变量 `PIXIV_PROXY` / `HTTPS_PROXY` / `HTTP_PROXY`）。

## 2. 执行与安全守则

1. **禁止泄露凭据**：绝不在命令输出、日志或回复中打印用户的 `PHPSESSID`。若需要登录态（例如拉取 R-18、私密收藏或会员热门排序），告诉用户在本地终端执行：
   ```bash
   python3 ~/.gemini/config/plugins/pixiv/skills/pixiv/scripts/pixiv_fetch.py auth set
   ```
   按提示粘贴浏览器的 `PHPSESSID` 即可安全存入 macOS Keychain。
2. **控制批量规模**：用户未明确指定数量时，默认 `--limit 5`；若用户要求一次拉取超过 30 部作品，先提示耗时会较长并确认是否继续。
3. **如实汇报结果**：解析 `--json` 返回值，向用户展示：
   - 成功拉取的作品清单（标题、画师、作品 ID、Pixiv 原页链接 `https://www.pixiv.net/artworks/<id>`）；
   - 每个已保存本地文件的可点击 `file://` 链接；
   - 若遇到动图（Ugoira，仅下载封面图）、403/需登录或网络异常，明确告知原因和解决建议。
