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
- 包里不能放密钥、口令、客户数据和生产地址，凭据留到安装后的配置里填。

## 4. 提交检查

```
scene_package action="submit" path="<path>"
```

手边没有 scene_package 时先用 tool_search 搜 `scene_package` 加载它（它只在企业版里有）。

- 通过：请用户点卡片上的「安装」；装好后场景在场景管理和 SOC 菜单里能看到，有页面的从顶栏或菜单打开。
- 没通过：按返回的问题改 `path` 里的文件，再 submit，直到通过。不要让用户自己改文件或重新上传。
- 提示同 ID 的场景已经存在：换一个 `--id` 重新生成；要做已装场景的新版本，把 index.json、两个 manifest.json 和 workspace.json 里的 version 一起改成新版本号再 submit，然后请用户到场景管理里这个场景的版本页确认更新。
- 只做计划的会话不能 submit，请用户切到执行后再提交；沙箱里运行的会话也不能 submit，请用户换一个不在沙箱里的会话。

## 不做的事

- 不直接写 Hub 目录或插件目录，不调用 `/api/hub` 接口，不替用户安装、更新或卸载场景：这些都由用户在卡片或场景管理里点。
- 不引用这里没有的能力，不把别处的密钥或配置复制进包里。
