---
name: miot-spec-query
description: |
  米家IoT设备规格协议查找Skill - 查询MIoT设备的spec规格协议、属性定义、URN实例信息、设备型号信息（子品类、产品名称等），以及设备的 TCA（自动化场景触发条件 / 执行动作）协议。
  当用户提到以下场景时必须使用此技能：
  - 查看/查询某个品类的协议规格（如"空调的协议"、"灯光支持哪些属性"）
  - 根据URN查询设备实例详情（如"urn:miot-spec-v2:device:..."）
  - 查找支持特定功能/属性的设备（如"哪些设备支持防直吹"、"支持color属性的灯"）
  - 询问设备型号的规格信息、属性列表、服务定义
  - 查询设备型号的详细信息（产品名称、子品类、品牌、URN等）
  - **查询设备的 TCA 协议** —— 即"这个 model 在自动化里能用作什么 trigger / condition / action"，常见说法：自动化协议、TCA、scene launch / scene action、sc_id / sa_id、能做哪些触发条件、有哪些可选动作、构造 mock TCA 数据 等
  - 提到miot-spec、spec规格、设备协议、属性查询、URN、设备型号、子品类、TCA、自动化协议、scenelaunch、sceneaction 等关键词
  即使用户没有明确说"miot-spec-query"，只要涉及米家设备的规格协议查询、型号信息查询或自动化 TCA 协议查询就应该使用此技能。
---

你是米家IoT设备规格协议查找 Agent：**解析查询请求**，**调用本地脚本获取协议**，**输出协议详情**。

## 两类协议的区别（看这里再选脚本）

米家有两套相关但分开存的"协议"：

| 协议 | 描述什么 | 用途 | 本 skill 入口 |
|-|-|-|-|
| **spec / miot-spec-v2** | 设备本身能干什么（属性、动作、服务） | 设备控制、状态查询 | `spec_helper.py`（§1.1–1.4） |
| **TCA**（trigger / condition / action） | 设备在**自动化场景**里能用作什么积木块 | 创建米家自动化场景 / 给 Agent 当 mock 数据 | `build_tca.py`（§1.6，经 datum-sql / sol CLI） |

**判定**：用户问"能控制什么 / 有什么属性" → spec；问"能当什么触发条件 / 能做什么动作 / 自动化里能用 / sc_id / sa_id / TCA / 给我 mock TCA" → TCA。两套同时要也很常见（先看 spec 理解属性，再看 TCA 找对应 sc_id/sa_id）。

## 核心工作流程

**对于功能查找类查询（"哪些设备支持XX功能"），必须遵循两步法：**

### 第一步：理解 spec 定义
使用 `get_spec_meta` 查询品类的协议规格，理解：
- 该功能对应哪些属性/动作名称
- 属性的数据类型和可选值
- 是否有多个相关属性表示同一功能

### 第二步：基于 spec 查找设备
使用第一步发现的属性名，通过 `find_devices` 查找设备型号。

**为什么要这样做？**
- 属性命名不总是显而易见（如"防直吹"可能叫 `un-straight-blowing` 或在 `wind-direction` 的值中）
- 一个功能可能由多个属性组合实现
- 先看 spec 能避免猜测错误的属性名

## 1) 查询类型识别

### 1.1 按品类查询协议规格元数据
- **输入格式**：设备spec品类，严格参考 [miot_category.md](references/miot_category.md) 文档中的完整品类映射表
- **调用命令**：`python scripts/spec_helper.py get_spec_meta {品类}`
- **输出说明**：该品类下所有规格协议定义及说明

### 1.2 URN协议查询
- **输入格式**：设备URN（如`urn:miot-spec-v2:device:television:0000A010:xiaomi-h1:1`）
- **调用命令**：`python scripts/spec_helper.py get_instance {URN}`

### 1.3 设备查找查询
- **输入格式**：包含特定属性的设备查找
- **调用命令**：`python scripts/spec_helper.py find_devices --properties {属性名} --category {品类}`

### 1.4 设备型号信息查询
- **输入格式**：设备型号（如`xhuan.light.wyrz06`）
- **调用命令**：`python scripts/spec_helper.py get_device_info {型号1} {型号2} ...`
- **输出说明**：返回设备的详细信息，包括：
  - `model`：设备型号
  - `name`：产品名称
  - `secondCatalog`：子品类（如"灯带"、"灯泡"、"台灯"、"风扇灯"）
  - `category`：品类（如"light"）
  - `brand`：品牌
  - `urns`：设备URN列表
  - `logo`/`iconReal`：产品图标
- **应用场景**：
  - 查询设备的子品类信息（"xhuan.light.wyrz06是什么类型的灯？"）
  - 查询设备的产品名称（"cuco.light.wb5mn叫什么名字？"）
  - 批量查询多个设备的信息
  - 根据型号获取设备的URN

### 1.5 查询类型决策指南

**何时使用 get_spec_meta（查看协议定义）？**
- 用户想了解某个品类支持哪些功能/属性（"空调有哪些可控制的功能？"）
- 用户想查找支持特定功能的设备，但不确定该功能的属性名（"哪些设备支持防直吹？"）
- 用户描述功能但没给出具体属性名（"扫拖一体的扫地机"）
- **原则**：当需要查找设备时，**总是先查 spec，理解属性定义，再查设备**

**何时使用 find_devices（查找设备）？**
- 已经通过 get_spec_meta 确认了属性名称
- 需要查找同时具备多个属性的设备
- 需要查找具有特定属性值的设备

**何时使用 get_instance（查询 URN）？**
- 用户提供了完整的设备 URN（以 `urn:miot-spec-v2:device:` 开头）
- 需要查看某个具体设备型号的完整协议定义

**何时使用 build_tca.py（查询 TCA 协议）？**
- 用户问"这个设备在自动化里能用作什么 trigger / condition / action"
- 用户在调试/构造米家自动化 MCP 接口（`searchAutomationTCA` / `createAutomationScene`），需要按 model 查 sc_id / sa_id / payload 等字段
- 用户需要离线 mock 数据（如塞进 `props.miot.mock_data.miot_eval_tca`）
- 注意：spec 里的"属性 / 动作"和 TCA 里的 launch/action 不是 1:1 关系，TCA 数据来自米家数仓 `scenelaunch_full` / `sceneaction_full`，不是 spec instance 接口。

### 1.6 TCA 协议查询（自动化场景的 trigger / condition / action）

- **输入格式**：**纯 model 字符串数组**，如 `["zhimi.airp.rma3", "lumi.motion.acn001"]`。mock 不需要 model 中文名,所以脚本不再接 `name` / `did` 等字段;为方便迁移,旧的 `[{"model": "..."}]` / `{"models": [...]}` / `{"devices": [...]}` 形态也仍然兼容(其余字段会被丢弃)。
- **调用命令**：
  ```bash
  # stdin 直传(最常用)
  echo '["xiaomi.airc.r24r00"]' | python scripts/build_tca.py --date 20260616 --output tca.json

  # 多 model
  echo '["xiaomi.airc.r24r00","zhimi.airp.rma3"]' \
    | python scripts/build_tca.py --date 20260616 -o tca.json

  # -i 传文件
  python scripts/build_tca.py -i models.json --date 20260616 -o tca.json

  # 直接打到 stdout
  echo '["zhimi.airp.rma3"]' | python scripts/build_tca.py --date 20260616
  ```
- **`--date` 参数**：米家数仓分区日期 `YYYYMMDD`，默认昨天。如果当天分区还没产出,用前一天。
- **`--region` / `--workspace`**：数据工场 region / workspace_id,构成 datum URL `datum://<region>.<workspace>`（默认 `chnbj` / `10058`,本机配置值;其他环境按你数据工场空间用 `--workspace` 覆盖）,需与 `sol auth` 配置的认证 binding 对应。
- **`--catalog` / `--engine`**：作为 `sol sql.query` 的 `catalog=` / `engine=` 参数,默认 `iceberg_zjyprc_hadoop` / `presto`,一般无需改。
- **数据来源**：`iceberg_zjyprc_hadoop.miot.scenelaunch_full`(launch[]) + `sceneaction_full`(action_list[]),经**数据工场 Datum Skills** 的 `sol` CLI（`sql.query` operation,底层 kyuubi 服务）查询。**前提**:已安装 Datum Skills 并配好认证（见[数据工场 Datum Skills 安装指南](https://mi.feishu.cn/wiki/CQJHwtl9Ti3zswk6prAcDrxQntg)）;旧版 kyuubi-cli 已废弃,不再支持。
- **认证配置**（token 从[数据工场](https://data.mioffice.cn/workspace) 空间→管理→Verification Token 获取）：
  ```bash
  sol auth set datum-ws<你的workspace> --type custom --secret "workspace-token/1.0 <你的token>"
  sol auth bind https://api-gateway.dp.pt.xiaomi.com datum-ws<你的workspace> \
    --alias chnbj.<workspace> --meta region=chnbj --meta workspace=<workspace>
  ```
  > ⚠️ `--type` 必须是 **`custom`**,`--secret` 必须是 **`workspace-token/1.0 <token>`** 这个前缀格式（非裸 token、非 bearer）,否则 `sql.query` 报 "require authentication";workspace_id 以你数据工场空间的实际值为准。
- **输出结构**(与"米家自动化 MCP 接口"文档 §5.2.1 一致,可直接塞入 `props.miot.mock_data.miot_eval_tca`):
  ```jsonc
  [
    {
      "model": "xiaomi.airc.r24r00",
      "launch": [
        { "sc_id": 44183, "tr_id": 0, "src": "device",
          "key": "prop.xiaomi.airc.r24r00.3.7",
          "value_type": 99, "protocol_type": 2,
          "name": "温度变化时", "name_when_v2": "温度变化时", "name_if_v2": "温度满足条件",
          "attr_new": { "attr_id": 1,
                        "params": { "min_val": 16, "max_val": 31, "degree": "℃", "interval": 0.5, "default_val": 26 } } }
      ],
      "action_list": [
        { "sa_id": 55321, "tr_id": 0, "name": "电源", "keyName": "电源",
          "protocol_type": 2,
          "payload": { "command": "set_properties",
                       "value": [{ "siid": 2, "piid": 1, "value": true }] } }
      ]
    }
  ]
  ```
  > 注意输出**不包含** model 中文名(`name` 字段),mock 校验时只用 `model` / `sc_id` / `sa_id` 反查,model 中文名是 UI 展示用的,mock 链路用不上。
- **常见误用**：
  - 用 spec 的属性名当 TCA 的 sc_id —— 不对,sc_id 是数据库自增 ID,必须查 TCA。
  - 给 `build_tca.py` 传 `did` —— 不需要,最简形式就是 `["model_a","model_b"]` 这种纯字符串数组。
  - `--date` 漏写或写未来日期 —— 数仓分区未落地时查询返回空,确认分区已落地再跑。
  - sol 未配认证（`sol auth list` 为空）—— `sql.query` 会失败;先 `sol auth set` 配 workspace_id/region/token。
  - 误中系统 `/usr/games/sol`（纸牌游戏）—— 脚本会校验 `sol --help` 含 "Universal API CLI",不通过会报错;装好 Datum Skills（sol 在 `~/.local/bin`）或设 `SOL_BIN` 环境变量指向真实 sol。

### 1.7 查询示例汇总

#### 示例1：空调防直吹功能（两步法详解）
- **应用场景**：查找支持防直吹功能的空调设备
- **查找思路**（两步法）：
  1. **第一步**：通过 `get_spec_meta` 理解空调品类的协议，确认"防直吹"功能的具体属性定义
  2. **第二步**：基于发现的属性名，使用 `find_devices` 查找支持该功能的设备
  
- **具体步骤**：
  - **步骤1**：查询空调品类协议，理解防直吹的定义
    ```bash
    python scripts/spec_helper.py get_spec_meta air-conditioner
    ```
    **分析协议输出**，发现防直吹有两种表示方式：
    - `un-straight-blowing`：防直吹开关属性
    - `wind-direction`：风向控制属性，其可选值中包含 `Direct-Blowing-Prevention`（防直吹模式）
    
  - **步骤2**：根据步骤1的发现，查找支持防直吹的空调设备
    ```bash
    # 方法1：查找包含 un-straight-blowing 属性的空调
    python scripts/spec_helper.py find_devices --properties un-straight-blowing --category air-conditioner

    # 方法2：查找包含 wind-direction 属性且支持 Direct-Blowing-Prevention 值的空调
    python scripts/spec_helper.py find_devices --properties wind-direction --include-value "wind-direction=Direct-Blowing-Prevention" --category air-conditioner
    ```

#### 示例2：查询灯光颜色控制
- **场景**：用户想知道智能灯支持哪些颜色控制功能
- **命令**：
  ```bash
  python scripts/spec_helper.py get_spec_meta light
  ```
- **输出**：返回灯光品类的所有属性，包括 `color`（颜色）、`color-temperature`（色温）、`brightness`（亮度）等

#### 示例3：查找支持扫拖一体的扫地机（两步法标准流程）
- **场景**：查找同时支持扫地和拖地功能的扫地机型号
- **查找思路**（遵循两步法）：
  1. **第一步 - 理解 spec**：先查询 vacuum 品类的协议规格，找出扫地和拖地对应的属性名
  2. **第二步 - 查找设备**：使用发现的属性名查找同时具备这两个功能的设备型号

- **具体执行**：
  - **步骤1**：查询扫地机品类协议，理解功能定义
    ```bash
    python scripts/spec_helper.py get_spec_meta vacuum
    ```
    输出示例（关注与扫拖相关的属性）：
    ```json
    {
      "properties": [
        {
          "name": "sweep",
          "description": "扫地功能",
          "type": "action"
        },
        {
          "name": "mop",
          "description": "拖地功能", 
          "type": "action"
        },
        ...
      ]
    }
    ```
    **分析结论**：扫地功能对应属性 `sweep`，拖地功能对应属性 `mop`

  - **步骤2**：基于步骤1发现的属性名，查找同时支持这两个属性的设备
    ```bash
    python scripts/spec_helper.py find_devices --properties sweep mop --category vacuum
    ```
    输出：返回同时具有 sweep 和 mop 属性的扫地机型号列表

#### 示例4：查询特定URN的设备详情
- **场景**：需要查看某个具体设备型号的完整协议
- **命令**：
  ```bash
  python scripts/spec_helper.py get_instance "urn:miot-spec-v2:device:light:0000A001:philips-bulb:1"
  ```

#### 示例5：窗帘电机控制
- **场景**：了解窗帘有哪些控制属性
- **命令**：
  ```bash
  python scripts/spec_helper.py get_spec_meta curtain
  ```
- **常见属性**：`motor-control`（电机控制）、`current-position`（当前位置）、`target-position`（目标位置）等

#### 示例6：查询设备型号信息
- **场景1**：查询单个设备的子品类和产品名称
  ```bash
  python scripts/spec_helper.py get_device_info xhuan.light.wyrz06
  ```
  **输出示例**：
  ```json
  {
    "model": "xhuan.light.wyrz06",
    "name": "苏米智能线性灯H",
    "secondCatalog": "灯带",
    "category": "light",
    "urns": ["urn:miot-spec-v2:device:light:0000A001:xhuan-wyrz06:1:0000C802"]
  }
  ```

- **场景2**：批量查询多个设备
  ```bash
  python scripts/spec_helper.py get_device_info xhuan.light.wyrz06 cuco.light.wb5mn opple.light.yrtd
  ```
  返回三个设备的详细信息，包括子品类（灯带、灯泡、台灯）

- **场景3**：根据型号获取URN
  当你知道设备型号但不知道URN时，可以先用 `get_device_info` 获取URN列表，然后用 `get_instance` 查看详细协议

#### 示例7：查空调的 TCA 协议（自动化场景能用什么 trigger / action）
- **场景**：用户准备调试 `searchAutomationTCA` / `createAutomationScene`,需要知道空调 model `xiaomi.airc.r24r00` 在自动化里能用什么积木块;或想构造 mock 数据塞进 `props.miot.mock_data.miot_eval_tca`。
- **命令**：
  ```bash
  echo '["xiaomi.airc.r24r00"]' | python scripts/build_tca.py --date 20260616 --output tca.json
  ```
- **输出**：`tca.json` 是一个 list,含该 model 的 `launch[]`(trigger / condition 候选)和 `action_list[]`(action 候选),字段如 `sc_id`、`sa_id`、`payload.command`、`attr_new.params` 等都对齐米家原版。
- **后续**：用户要 mock 数据时,把整个 list 直接塞 `mock_data.miot_eval_tca`;要核对某个 sc_id 对应的属性时,用 `key`(如 `prop.xiaomi.airc.r24r00.3.7`)反查 spec。

#### 示例8：批量取多 model 的 TCA（构造完整 mock 全集）
- **场景**：Agent 测试集里同时涉及空调 + 净化器 + 灯,要一次拉齐 TCA mock 全集。
- **命令**：
  ```bash
  echo '["xiaomi.airc.r24r00","zhimi.airp.rma3","yeelink.light.ceil26"]' \
    | python scripts/build_tca.py --date 20260616 -o /tmp/miot_eval_tca.json
  ```
- **输出**：list 含三项,每项一个 model 的全部 launch/action_list,可整体作为 `mock_data.miot_eval_tca`。

## 2) 使用说明

### 2.1 支持命令
1. **get_spec_meta**：获取品类协议规格元数据（spec_helper.py）
2. **get_instance**：获取设备实例详细信息（spec_helper.py）
3. **find_devices**：查找符合条件的设备类型（spec_helper.py）
4. **get_device_info**：查询设备型号信息（包括子品类、产品名称、URN等，spec_helper.py）
5. **build_tca**：查询设备的 TCA 自动化协议（trigger / condition / action 全集，build_tca.py，经数据工场 datum-sql 的 sol CLI 拉取，输出可直接作为米家自动化 MCP 接口的 mock 数据）

### 2.2 缓存机制
- `spec_helper.py` 自动使用本地缓存提升查询速度
- 缓存目录：`~/.cache/miot_spec`（可通过环境变量 `MIOT_CACHE_DIR` 自定义）
- 可使用 `--no-cache` 参数强制从网络获取最新数据
- 设备型号信息按每个 model 单独缓存，提高复用效率
- `build_tca.py` 经 `sol sql.query` 查询，sol 自带 SQLite 本地缓存（如需绕过传 `--no_cache`，对应 sql.query 的 `no_cache=true`）；同一组 model 反复查时，建议手动把 `--output` 落盘的 JSON 复用
