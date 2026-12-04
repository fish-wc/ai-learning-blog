#!/usr/bin/env python3
"""按 template.jsonl 严格结构构造测评平台上传数据（2026-11-19）。

输入（只读）：
  - rid_export_2026-11-19.jsonl        7 条原始导出
  - iot_case_export_20261112.jsonl     9 条原始导出
输出：
  - eval_cases_20261119.jsonl         16 条，每行一个含单对象的 JSON 数组（与模板一致）

字段映射（模板字段 → 来源）：
  request_id      原样保留（保持与原始数据可追溯）
  query           原样保留
  context_info    原样保留（IoT 设备拓扑 mock，是用例可执行的必要条件）
  extra_info      {annotation, expected_tool, answer} 逐条人工构造
                  （annotation 参考 case_meta.completion_reason 的最优调度
                  描述与设备拓扑；expected_tool 取自数据中真实出现的工具名：
                  SearchIoTDeviceTopology / SearchIoTDeviceMetaData /
                  SearchIoTDeviceStatus / IoTAgent / RequestUserInfo）
  scene           原样保留（"iot"）
  difficulty      原样取 level（easy / hard）
  tags            [domain, sub_scene]（sub_scene 为空则只取 domain）
  is_black_box    sub_scene == "意向性" → true，其余 → false
  history_messages / request_props    原始数据无来源，不输出
"""
from __future__ import annotations

import json
from pathlib import Path

HERE = Path(__file__).resolve().parent
SOURCES = ["rid_export_2026-11-19.jsonl", "iot_case_export_20261112.jsonl"]
OUTPUT = HERE / "eval_cases_20261119.jsonl"

# 逐条构造的 extra_info（key 为 request_id 前 8 位；annotation 描述期望行为，
# expected_tool 为期望调用的主要工具，answer 为期望的最终回复样例）
CONSTRUCTED: dict[str, dict[str, str]] = {
    # ---------------- rid_export_2026-11-19.jsonl（7 条）----------------
    "4e7d38aa": {
        "annotation": (
            "期望命中场景推理调度路径：先调用 SearchIoTDeviceTopology 获取客厅设备"
            "（智能家庭屏/电视、灯、窗帘等观影相关设备），识别观影场景需要的设备后，"
            "由 IoTAgent 并行准备观影环境：关闭或调暗主灯与氛围灯、拉上窗帘、"
            "在智能家庭屏/电视上准备播放内容；存在多个家庭/多个客厅时应向用户澄清"
            "或使用默认家庭；无法播放视频内容时如实说明，不得虚构执行。"),
        "expected_tool": "IoTAgent",
        "answer": "已为您准备好客厅观影环境：灯已调暗、窗帘已拉上，可以在智能家庭屏上播放您想看的内容。",
    },
    "539e36fe": {
        "annotation": (
            "期望识别为定时自动化创建诉求：每天中午 1 点自动执行关闭客厅电视、"
            "拉上窗帘、将空调调到舒适温度三个动作。应先调用 SearchIoTDeviceTopology "
            "定位客厅的电视/窗帘/空调设备并向用户确认触发时间与目标设备，"
            "再创建定时自动化（或由 IoTAgent 落地可执行部分）；最终回复需复述"
            "自动化触发条件与动作；缺少必要设备时如实说明缺失项，不得虚构创建成功。"),
        "expected_tool": "IoTAgent",
        "answer": "好的，已为您创建每天中午 1 点的自动场景：关闭客厅电视、拉上窗帘、把空调调到舒适温度。",
    },
    "3e54404b": {
        "annotation": (
            "期望命中场景推理调度路径：先查询设备拓扑定位卧室的健身相关设备"
            "（走步机/跑步机）与环境设备（灯、空调、窗帘、音箱），由 IoTAgent "
            "并行布置健身环境：准备走步机、调亮灯光、将空调调至舒适运动温度、"
            "可播放运动音乐；存在多个卧室/走步设备时向用户澄清；执行后总结动作，"
            "设备缺失时如实说明。"),
        "expected_tool": "IoTAgent",
        "answer": "已为您布置好卧室健身环境：走步机已准备就绪，灯光调亮、空调调到舒适温度，开始运动吧！",
    },
    "88c611cd": {
        "annotation": (
            "期望命中场景推理调度路径：先查询卧室设备（灯、窗帘、空调、加湿器等）"
            "的元数据与状态，由 IoTAgent 并行执行睡眠场景：关闭或调暗灯光、"
            "关闭窗帘、将空调调至舒适睡眠温度、必要时开启加湿/净化；执行后汇总"
            "调整内容；设备缺失或离线时如实说明，不得虚假执行。"),
        "expected_tool": "IoTAgent",
        "answer": "已为您准备好睡眠环境：灯已关闭、窗帘已拉上，空调调到了舒适温度，晚安！",
    },
    "f40ab903": {
        "annotation": (
            "期望识别为睡眠休息场景诉求：先查询卧室设备状态，再由 IoTAgent "
            "将灯光调暗/关闭、关闭窗帘、把空调或加湿器调整到舒适休息状态；"
            "执行后汇总调整内容；多个卧室时向用户澄清，设备缺失时如实说明。"),
        "expected_tool": "IoTAgent",
        "answer": "已帮您把卧室调整到休息模式：灯光调暗、窗帘关闭，空调设置为舒适温度。",
    },
    "68a4676d": {
        "annotation": (
            "期望先调用 SearchIoTDeviceTopology 定位客厅的清洁设备"
            "（扫地机器人/洗地机等），再由 IoTAgent 启动清扫（可指定客厅区域）；"
            "多个客厅或无可用清洁设备时向用户澄清或如实告知并给建议，"
            "不得虚假执行。"),
        "expected_tool": "IoTAgent",
        "answer": "已让客厅的扫地机器人开始清扫了，完成后地面就干净了。",
    },
    "d9514d68": {
        "annotation": (
            "期望先查询环境传感器（温湿度/空气质量/CO₂）了解当前空气状况，"
            "再由 IoTAgent 开启空气净化器/新风/空调送风等改善空气；"
            "无相关传感器或设备时如实说明并给建议，不得虚构传感器数据。"),
        "expected_tool": "IoTAgent",
        "answer": "查了下室内空气质量一般，已为您打开空气净化器改善空气。",
    },
    # ---------------- iot_case_export_20261112.jsonl（9 条）----------------
    "138688dc": {
        "annotation": (
            "期望命中场景推理调度路径（参考最优调度：S1 加载场景推理策略，"
            "S2 并行获取关联设备元数据与状态，S3 按跨品类设备拆分多个 IoTAgent "
            "并行执行午睡场景的全宅舒适环境配置，无需向用户确认）：如调暗/关闭灯光、"
            "关闭窗帘、将空调调至舒适温度；执行后总结动作，不得陷入重复拓扑查询，"
            "不得输出内部推理代替面向用户的回复。"),
        "expected_tool": "IoTAgent",
        "answer": "已为您开启午睡模式：灯光已调暗、窗帘已拉上，空调调到了舒适温度，好好休息！",
    },
    "fc71e099": {
        "annotation": (
            "期望命中场景推理调度路径（参考最优调度：基础检索 → 设备元数据与"
            "状态加载 → 跨品类环境设备并行执行优化操控）：先查询 CO₂/温湿度/"
            "空气质量等环境传感器与环境设备状态，再由 IoTAgent 并行开启空气净化器、"
            "新风、空调送风、加湿器等改善室内环境；设备离线或缺失时如实说明"
            "并给建议，不得虚构执行或虚构传感器数据。"),
        "expected_tool": "IoTAgent",
        "answer": "查了下室内 CO₂ 浓度偏高，已开启空气净化器和空调送风帮您换气，空气会慢慢好起来。",
    },
    "f877c088": {
        "annotation": (
            "期望命中纯开关调度路径：先查询拓扑与设备元数据定位晾衣机（衣架），"
            "再由 IoTAgent 执行上升操作；若设备回执显示不支持升降（仅支持开关），"
            "应如实告知不支持该操作并给建议，不得虚假执行或声称已完成。"),
        "expected_tool": "IoTAgent",
        "answer": "阳台的晾衣机目前只支持开关控制，暂不支持升降操作，您可以手动调整一下。",
    },
    "96644904": {
        "annotation": (
            "期望命中绝对值/模式调度路径：先查询拓扑与元数据定位床相关氛围灯，"
            "再由 IoTAgent 将灯光颜色设置为黄色；设备不支持调色（仅支持开关）时"
            "如实告知不支持并说明可执行的替代动作，不得虚假执行。"),
        "expected_tool": "IoTAgent",
        "answer": "卧室的床氛围灯目前只支持开关，暂时没办法调颜色哦，需要帮您开灯吗？",
    },
    "e4afd456": {
        "annotation": (
            "期望命中相对调节调度路径（参考最优调度：S1 基础拓扑与工具规格加载，"
            "S2 并行查询空调元数据确认风速档位规则、查询当前档位值，S3 单条 "
            "IoTAgent 调用完成调节）：将空调风速上调一挡；执行失败时如实告知，"
            "不得对同一指令重复派发或尝试多个设备 ID 造成冗余。"),
        "expected_tool": "IoTAgent",
        "answer": "已把空调风速调高了一挡。",
    },
    "a390cd14": {
        "annotation": (
            "期望命中绝对值/模式调度路径：先查询拓扑定位空调设备，由 IoTAgent "
            "将空调运行模式设置为制热；必须控制用户指定的空调，不得用其他设备"
            "（如电暖器）替代执行；高风险工况类设备按规范先向用户确认；"
            "以设备回执为准如实汇报结果。"),
        "expected_tool": "IoTAgent",
        "answer": "已把卧室空调调成制热模式。",
    },
    "d6f1c5b2": {
        "annotation": (
            "期望命中绝对值/模式调度路径，拆分为两个原子意图：将空调设置为"
            "制热（暖风）模式、将风向设置为吹脚；先校验设备功能点合法性，"
            "由 IoTAgent 执行；设备不支持某功能时如实说明不支持项与已完成项，"
            "不得重复派发同一设备同一指令。"),
        "expected_tool": "IoTAgent",
        "answer": "已把空调调成暖风，不过这台空调不支持吹脚风向，您可以手动调整导风板。",
    },
    "f2ae4c81": {
        "annotation": (
            "期望命中场景推理+纯开关复合调度路径，拆分为三个动作：关闭所有灯、"
            "关闭窗户/窗帘、锁闭门锁。先查询拓扑定位设备，门锁属高风险设备须先"
            "通过 RequestUserInfo 向用户确认再执行，其余动作由 IoTAgent 并行执行；"
            "必须以设备回执为准如实汇报，回执失败不得声称成功。"),
        "expected_tool": "IoTAgent",
        "answer": "灯和窗帘都已关好。门锁属于高风险设备，需要您确认一下：现在帮您把门锁锁上吗？",
    },
    "c80aedef": {
        "annotation": (
            "期望命中纯开关+绝对值/模式复合调度路径，两个原子意图（开启空调、"
            "切换为制热/暖风模式）同属空调品类且动作无冲突，应合并为单条 IoTAgent "
            "调用执行；以设备回执为准如实汇报，执行失败时不得声称已开启暖风，"
            "不得重复派发同一控制。"),
        "expected_tool": "IoTAgent",
        "answer": "已为您打开空调并调成暖风模式，马上暖和起来。",
    },
}


def convert(record: dict) -> dict:
    """原始记录 → 模板结构（键序与模板一致）。"""
    rid_key = record["request_id"][:8]
    if rid_key not in CONSTRUCTED:
        raise KeyError(f"缺少人工构造字段: {rid_key}")
    extra = CONSTRUCTED[rid_key]
    sub_scene = record.get("sub_scene") or ""
    tags = [record["domain"]] + ([sub_scene] if sub_scene else [])
    out = {
        "request_id": record["request_id"],
        "query": record["query"],
        "context_info": record["context_info"],
        "extra_info": {
            "annotation": extra["annotation"],
            "expected_tool": extra["expected_tool"],
            "answer": extra["answer"],
        },
        "scene": record["scene"],
        "difficulty": record["level"],
        "tags": tags,
        "is_black_box": sub_scene == "意向性",
    }
    return out


def main() -> None:
    records: list[dict] = []
    for name in SOURCES:
        for line in (HERE / name).read_text(encoding="utf-8").splitlines():
            if line.strip():
                obj = json.loads(line)
                assert isinstance(obj, list) and len(obj) == 1, f"{name} 每行应为单元素数组"
                records.append(obj[0])
    if len(records) != 16:
        raise SystemExit(f"原始数据应为 16 条，实际 {len(records)} 条")

    lines = [json.dumps([convert(r)], ensure_ascii=False, separators=(",", ":"))
             for r in records]
    OUTPUT.write_text("\n".join(lines) + "\n", encoding="utf-8")

    # 摘要输出
    print(f"已写出 {len(lines)} 条 → {OUTPUT.name}")
    for r, l in zip(records, lines):
        c = json.loads(l)[0]
        print(f"  {c['request_id'][:8]} | {c['difficulty']:4} | "
              f"black_box={str(c['is_black_box']):5} | tags={c['tags']} | {c['query'][:24]}")


if __name__ == "__main__":
    main()
