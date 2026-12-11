# 官网部署说明

源码：本目录 `index.html` / `styles.css` / `main.js`  
线上：https://guidanghe.apps.grok.bot/

## 仓库对照（Mac 拉取用哪个）

| 仓库 | 作用 | 网页位置 |
| --- | --- | --- |
| GitHub `ypjn/guidanghe` | 产品主仓 | `website/`。2026-12-11 起以对准 `v1.8.3-20261205` 的这份为准。`product/desktop-finish-win` 里的 `website/` 仍是更早的 `v1.8.3` 链接 |
| Cursor Origin `easton-liu/guidanghe` | Apps 发布仓 | 根目录 `index.html` / `styles.css` / `main.js`。发布前线上仍可能是旧的 1.8.1 |

Mac 拉取产品仓：

```sh
git clone https://github.com/ypjn/guidanghe.git
cd guidanghe
git fetch origin
git checkout main
# 网页在 website/
```

## 现状（2026-12-11）

- `website/` 的稳定下载是 `v1.8.3-20261205`。Windows 1.8.4-dev 写在同一页，不作为主下载。
- 线上 https://guidanghe.apps.grok.bot/ 仍是 1.8.1，主按钮还指向旧的 Windows 包。源码改完不会自动换掉线上页。
- 原因：Cloud Agent 的 `publish-app` 常**不能就地更新**已占用的 slug `guidanghe`，只会提出 `guidanghe-0a36` / `guidanghe-5bf3` 等**新站**提案；缺工具的 Agent 会话也无法发布。
- Windows 副屏上的 Publish 对话框，本机 Computer Use 点不到；**建议在 Mac 上确认托盘**。

## 正确发布（更新现有站，不要新建 slug）

1. 打开 [Apps 控制台](https://cursor.com/dashboard/apps) → 点开已有 **`guidanghe`**。
2. 若 Cursor / Cloud Agent 托盘里出现 Publish 对话框：
   - 目标是 **`guidanghe.apps.grok.bot` / 更新已有 guidanghe`** → **确认 Publish**
   - 目标是 **`guidanghe-xxxx` 新 slug** → **Not now / 关掉**，不要确认
3. 优先从已绑定目录重新发：
   - Origin 仓根目录三文件，或
   - 产品仓 `website/`（小包）
4. Publish 托盘必须是 **update 现有 guidanghe**，不是新 slug。
5. 若始终只能提新 slug：联系 Cursor 把 app `guidanghe` **重新绑定**到发布源 + 静态目录。

相关会话：

- 转载官网：https://cursor.com/agents/bc-d8ce447a-ada9-5005-aed4-b28eec0e91f6  
  （已确认 `main@1a629fd` 页面正确，但该会话**没有** `publish-app` 工具）

## 校验

`website/index.html` 里的稳定包校验值应是：

- Windows `a4c8744085f9019aca4c6b6dceee355b8151f34c3e5831feeda47bd8aed03b48`
- Mac `d322c123c2a9e1ccf4f2e4c1adb73144157e51cb2eddff6328fa1fcce2e9a433`

线上页在重新发布到现有 `guidanghe` 之后，才应出现这两个值。发布前看到 1.8.1 是旧站，不是这份源码。
