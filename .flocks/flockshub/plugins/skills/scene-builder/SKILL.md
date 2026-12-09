---
name: scene-builder
group: 系统辅助
description: 创建场景：在对话里从零新建一个 Flocks 场景（场景包）；脚本生成规范目录，补好说明和页面后用 scene_package 提交检查，通过后用户在卡片上点「安装」。用户说「创建场景」「新建场景」「做一个场景」「生成场景包」「把这些页面做成场景」时使用
---

# 创建场景

场景管理页只接收上传的场景包，不再从头新建。用户想做一个新场景时，用这个技能在对话里把场景包做出来，再交给 `scene_package` 按上传的同一套规则检查、登记。登记后场景出现在场景管理里（未安装），用户在结果卡片上点「安装」。

每一步只调用一次 bash，把命令里的 `<Base directory>` 换成本次 skill_load 返回的目录。名称、说明、路径这些参数每个都整体用单引号括起来；参数里本身有单引号 `'` 时写成 `'\''`，例如 `--name 'Analyst'\''s Dashboard'`。

## 1. 问清楚

用 question 工具，一次只问一个问题；用户已经说过的直接用，不再问。

- 场景名称（必填）和一句话用途。
- 要不要页面入口。默认要：生成一个「概览」页，场景从它打开。只编排已有能力、不需要页面的场景可以不要。
- 要复用哪些已有能力。场景只能引用插件：技能库里的技能、智能体、工作流，以及插件广场或工具清单里装上的工具插件、设备接入，写它们的插件 ID。bash、read、scene_package 这类 Rex 内置工具不是插件，不能引用；tool_search 查到的是工具函数名，要先确认它属于哪个工具插件再写那个插件的 ID。拿不准就用 flocks_skills 或对应的列表工具查准，不要编。
- 用户有现成的页面代码想放进场景：照常新建，再把需要的代码读出来写进新场景的页面。页面 ID 一律用新场景的（页面按 ID 全局查找，沿用原 ID 会和原来的页面打架），代码里写死的原页面地址、原页面 ID、工作区地址要一起改成新的；原工作区的 `access/` 访问契约不会跟着搬，需要的话照着重写：插件 ID 和契约 ID 都用新的，页面里 `api.contract()` 的调用一起改。

## 2. 生成场景包目录

目录放在运行信息里「Process files」给出的过程目录下（下面写作 `<过程目录>`）：

```sh
python3 '<Base directory>/scripts/create.py' --out '<过程目录>/scene-packages' --name '场景名称' --description '一句话用途'
```

可选参数：

- `--id 场景ID`：小写字母、数字和连字符；不给就按名称生成。
- `--category 业务分类`：SOC 菜单里的分组，例如「安全运营」「风险与漏洞」「资产管理」；不给按「安全运营」。
- `--ref 类型:ID`（可重复）：引用已有插件，例如 `--ref skill:ndr-alert-analysis --ref workflow:ndr-alerts-triage`；类型是 skill、agent、workflow、tool、device。
- `--no-webui`：不要页面入口；这时至少要有一个 `--ref`，一个都没有就先问用户要引用什么。
- `--version 1.0.0`：版本号，默认 1.0.0。

脚本只在 `--out` 下新建一个目录，不碰服务端。它输出一段 JSON：`path` 是场景包目录，另有 `id`、`workspaceId`、`pageId`、`files`。目录已存在时脚本会拒绝：直接改那个目录，或换一个 `--id`。

## 3. 补内容

用 read、write、edit 直接改 `path` 里的文件（写绝对路径）：

- `README.md`：按里面的小标题写清场景说明、适用人员与前置条件、使用方法、输入与输出、使用边界、版本变更，不能留空。
- 页面：入口文件以页面目录里 `manifest.json` 的 `entry` 为准（新建的是 `src/index.tsx`，一个默认导出组件的 React 页面），按用户要的内容改。多页面时照它再建一个页面目录，页面 ID 以场景 ID 开头，并加进 `workspace.json` 的分区。
- 引用能力：`plugins/components/<id>/manifest.json` 和 `component.json` 里的 `components` 要一起改，两边保持一致。
- 配置项：`plugins/components/<id>/config.schema.json` 的 `fields`；没有配置项就保持空列表。
- 场景要自己保存数据（记录、任务状态、缓存）：用场景数据服务，见下一节。
- 包里不能放密钥、口令、客户数据和生产地址，凭据留到安装后的配置里填。

## 数据存储

场景自己的数据（记录、任务状态、缓存）一律交给场景数据服务，不要自己建 SQLite 文件，也不写 SQL。主数据库是 PostgreSQL 的环境不接收直接写 SQLite 文件的场景包，运行时也会拦下；场景数据服务在两种主数据库上用法和结果一样，代码不用改。

数据是 JSON 记录，按「场景 ID、集合」存取，集合不用建，第一次写入就有：

- 技能脚本、工具插件：`from flocks.scene_data import SceneData`，`db = SceneData('<场景 ID>')`。技能脚本用 Flocks 自带的 Python 运行才能 import flocks：sh 里写 `"$FLOCKS_PYTHON" '<脚本路径>'`，Windows（bash 工具在 PowerShell 里执行）写 `& $env:FLOCKS_PYTHON '<脚本路径>'`。开了 Docker 沙箱时 bash 工具在容器里执行，容器里没有 `$FLOCKS_PYTHON` 和服务地址，调不到场景数据服务：要存数据的逻辑放进工具插件或工作流节点。
- 页面后端（页面目录下的 `api/handlers.py`，只能 import 标准库）：`db = ctx.services.scene_data.scene('<场景 ID>')`；错误类也从它上面取，如 `except ctx.services.scene_data.Conflict:`。
- 工作流的 python 节点：全局的 `scene_data`，场景 ID 作第一个参数，如 `scene_data.insert('<场景 ID>', 'events', {...})`。

```python
rid = db.insert('campaigns', {'name': 'Q4 演练', 'status': 'draft'})   # 传列表一次最多 1000 条
db.update('campaigns', rid, set={'status': 'running'}, inc={'sent': 1})
rows = db.find('campaigns', {'status': 'running', 'targets': {'gte': 100}}, order_by='-_created_at', limit=20)
n = db.count('campaigns', {'status': 'running'})
db.upsert('settings', {'id': 'mode', 'value': 'replay'})
db.delete_many('campaigns', {'status': 'done'})
```

另有 get、update_many、delete、batch（几个调用放进一个事务，要么全做要么全不做；回答超过上限时整批不做、抛 TooLarge，上限默认 64 MiB，工作流节点里约 1.25 MiB，工作流调低隔离节点的 RPC 上限 process_rpc_max_response_bytes 时随之变小）、collections，count 可以带 group_by。条件里直接给值是等于，运算符有 eq、ne、gt、gte、lt、lte、in、nin、contains、icontains、starts_with、has（列表含某个元素）、exists，`$or` 表示或；字段可以写点号路径，如 `asset.owner`。id、`_created_at`、`_updated_at` 由服务维护，别的字段不能以 `_` 开头；整数不能超出 64 位范围，更大的数自己转成字符串再存。出错抛 SceneDataError 的子类（InvalidArgument、Conflict、TooLarge、Unavailable 等），`str(err)` 以错误码开头，如 `conflict: ...`；工作流里隔离运行的节点收到的是 RuntimeError，消息同样以错误码开头。完整规则见《Flocks 场景套件规范》第 12 章。

旧场景已有的 SQLite 文件用导入命令搬进来：`"$FLOCKS_PYTHON" -m flocks.scene_data import '<场景 ID>' '<文件.db>'`，每张表变成一个集合。

改完代码先跑一遍检查，它列出代码自己写 SQLite 文件的地方（error，要改）：

```sh
"$FLOCKS_PYTHON" -m flocks.scene_data check '<path>'
```

Windows 上：

```powershell
& $env:FLOCKS_PYTHON -m flocks.scene_data check '<path>'
```

打包进来但不在 Flocks 里运行、自己带 SQLite 文件的程序（比如发到别的机器上跑的采集端），在文件前 20 行写 `# scene-data: standalone`，检查只提醒、不拦。

## 4. 提交检查

```
scene_package action="submit" path="<path>"
```

手边没有 scene_package 时先用 tool_search 搜 `scene_package` 加载它（它只在企业版里有）。

- 通过：请用户点卡片上的「安装」；装好后场景在场景管理和 SOC 菜单里能看到，有页面的从顶栏或菜单打开。
- 没通过：按返回的问题改 `path` 里的文件，再 submit，直到通过。不要让用户自己改文件或重新上传。报「不能再用自己的 SQLite 文件保存数据」的，按上一节改成场景数据服务。
- 提示同 ID 的场景已经存在：换一个 `--id` 重新生成；要做已装场景的新版本，把 index.json、两个 manifest.json 和 workspace.json 里的 version 一起改成新版本号再 submit，然后请用户到场景管理里这个场景的版本页确认更新。
- 只做计划的会话不能 submit，请用户切到执行后再提交；沙箱里运行的会话也不能 submit，请用户换一个不在沙箱里的会话。

## 不做的事

- 不直接写 Hub 目录或插件目录，不调用 `/api/hub` 接口，不替用户安装、更新或卸载场景：这些都由用户在卡片或场景管理里点。
- 不引用这里没有的能力，不把别处的密钥或配置复制进包里。
