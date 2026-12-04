# -*- coding: utf-8 -*-

# Created with IntelliJ IDEA.
# Author: allen
# Time: 2019-11-06 17:53

"""
description
"""
import requests
import json
import os
import concurrent.futures

supported_category = ["fan", "light", "air-purifier", "cooker", "outlet", "air-conditioner", "air-condition-outlet",
                      "vacuum",
                      "switch", "kettle", "air-monitor", "temperature-humidity-sensor", "television", "stb",
                      "humidifier", "fridge",
                      "curtain", "water-purifier", "air-fresh", "massage", "airer", "motor-controller", "diffuser",
                      "heater", "washer",
                      "water-heater", "bath-heater", "dehumidifier", "hood", "tv-box", "projector", "split-tv",
                      "walking-pad", "microwave-oven",
                      "ceiling-fan", "camera", "dishwasher", "electric-blanket", "pet-drinking-fountain",
                      "pet-feeder", "bed", "video-doorbell",
                      "foot-bath", "moxibustion", "water-dispenser", "oven", "mirror", "dryer", "treadmill",
                      "temperature-humidity-sensor",
                      "pressure-cooker", "health-pot", "juicer", "garbage-can", "window-opener", "fish-tank",
                      "integrated-stove", "massager",
                      "induction-cooker", "germicidal-lamp", "thermostat", "mosquito-dispeller", "air-fryer",
                      "electric-blanket", "flowerpot", "gateway",
                      "pillow", "multifunction-cooking-pot", "sofa", "mopping-machine", "cat-litter-box",
                      "relay", "control-panel",
                      "router"
                      ]

main_service_mapping = {
    "outlet": "switch",
    "relay": "switch",
    "control-panel": "switch",
    "camera": "camera-control",
    "cat-litter-box": "cat-toilet",
    "electric-power": "battery",
    "remote-control": "switch-sensor",
    "air-condition-outlet": "air-conditioner",
    "fridge": "fridge-chamber"
}

cache_dir = os.environ.get("MIOT_CACHE_DIR", os.path.expanduser("~/.cache/miot_spec"))

def get_all_device_types(useCache = True, only_released=False):
    def fromUrl():
        url = "http://miot-spec.srv/miot-spec-v2/instances?status=all"
        r = requests.get(url=url)
        return r.text
    cachePath = cache_dir + "/instances"
    if useCache and os.path.exists(cachePath):
        with open(cachePath, "r") as f:
            resp = f.read()
    else:
        resp = fromUrl()
        with open(cachePath, "w") as f:
            f.write(resp)

    obj = json.loads(resp)
    return [ins['type'] for ins in obj["instances"] if ins['status'] == 'released' or not only_released]

def get_device_instance(type, useCache = True):
    # print type
    def fromUrl():
        url = "http://miot-spec.srv/miot-spec-v2/instance?type=%s" % type
        r = requests.get(url=url)
        return r.text
    m = {}
    cachePath = cache_dir + "/spec/" + type
    f = None
    if useCache and os.path.exists(cachePath):
        # print("cache spec: " + type)
        with open(cachePath, "r") as f:
            for line in f:
                t, s = line.split("\t")
                m[t] = s
    if type not in m:
        # print("download spec: " + type)
        s = fromUrl()
        m[type] = s
        with open(cachePath, "w+") as f:
            f.writelines("%s\t%s\n" % (type, s))
    return m[type]

def load_cache():
    instances = get_all_device_types()
    with concurrent.futures.ThreadPoolExecutor(max_workers=30) as executor:
        executor.map(get_device_instance, instances)

def get_main_services(instance):
    category = instance["type"].split(":")[3]
    return [service for service in instance["services"] if service["type"].split(":")[3] == main_service_mapping.get(category, category)]

def get_spec_meta_by_category(category: str, use_cache: bool = True) -> dict:
    """
    按品类获取协议规格元数据

    Args:
        category: 设备品类，如 "air-conditioner", "light" 等
        use_cache: 是否使用缓存

    Returns:
        协议规格元数据字典
    """
    def from_url():
        url = f"http://pv.spec-visualizer.iot.mi.srv/api/voice_control/{category}"
        r = requests.get(url=url)
        r.raise_for_status()
        return r.text

    cache_path = f"{cache_dir}/spec_meta/{category}.json"

    if use_cache and os.path.exists(cache_path):
        with open(cache_path, "r", encoding="utf-8") as f:
            resp = f.read()
    else:
        resp = from_url()
        # 确保缓存目录存在
        os.makedirs(os.path.dirname(cache_path), exist_ok=True)
        with open(cache_path, "w", encoding="utf-8") as f:
            f.write(resp)

    return json.loads(resp)

def find_service_name_by_property_name(device_type, property_name):
    instance = get_device_instance(device_type)
    obj = json.loads(instance)
    service_names = []
    for s in obj["services"]:
        for p in s.get("properties", []):
            if p['type'].split(":")[3].replace("-", "_") == property_name:
                service_names.append(s["type"].split(":")[3])
                continue
    return service_names

def get_device_info(models, use_cache=True):
    """
    批量查询设备型号信息（包括子品类、产品名称、URN等）

    Args:
        models: 设备型号列表，如 ["xhuan.light.wyrz06", "cuco.light.wb5mn"]
        use_cache: 是否使用缓存

    Returns:
        设备信息列表，每个包含 model, name, secondCatalog, category, urns 等字段
    """
    results = []
    uncached_models = []

    # 检查缓存
    for model in models:
        cache_path = f"{cache_dir}/device_info/{model}.json"
        if use_cache and os.path.exists(cache_path):
            with open(cache_path, "r", encoding="utf-8") as f:
                cached_data = json.loads(f.read())
                results.append(cached_data)
        else:
            uncached_models.append(model)

    # 批量查询未缓存的型号
    if uncached_models:
        url = "http://pv.miot-spec.srv/internal/voiceDeviceInfo"
        headers = {'Content-Type': 'application/json'}
        r = requests.post(url=url, data=json.dumps(uncached_models), headers=headers)
        r.raise_for_status()

        new_data = json.loads(r.text)

        # 缓存每个结果
        os.makedirs(f"{cache_dir}/device_info", exist_ok=True)
        for item in new_data:
            model = item['model']
            cache_path = f"{cache_dir}/device_info/{model}.json"
            with open(cache_path, "w", encoding="utf-8") as f:
                json.dump(item, f, ensure_ascii=False, indent=2)
            results.append(item)

    return results

def find_device_types(include_properties=None, category=None, exclude_properties=None, include_value=None, only_main_service=False):
    def normalize(s):
        if s is None:
            return ""
        return str(s).lower().replace(" ", "").replace("_", "").replace("-", "")

    deviceTypes = []
    if include_properties is None:
        include_properties = set()
    if exclude_properties is None:
        exclude_properties = set()
    if include_value is None:
        include_value = {}

    searched_properties_norm = set([normalize(sp) for sp in include_properties])
    not_searched_properties_norm = set([normalize(sp) for sp in exclude_properties])
    include_value_norm = {(normalize(k), normalize(v)) for k, v in include_value.items()}

    for deviceType in get_all_device_types(True, True):
        try:
            if category and deviceType.split(":")[3] != category:
                continue
            if deviceType.split(":")[3] not in supported_category:
                continue
            spec = get_device_instance(deviceType, True)
            obj = json.loads(spec)
            all_properties_norm = set()
            values_norm = set()
            if only_main_service:
                services = get_main_services(obj)
            else:
                services = obj["services"]
            for s in services:
                properties = []
                properties.extend(s.get("properties", []))
                properties.extend(s.get("actions", []))
                for p in properties:
                    if "miot-spec-v2" in p["type"]:
                        property_name = p["type"].split(":")[3]
                        property_name_norm = normalize(property_name)
                        all_properties_norm.add(property_name_norm)
                        for item in p.get('value-list', []):
                            values_norm.add((property_name_norm, normalize(item.get('description'))))

            if searched_properties_norm.issubset(all_properties_norm) and not not_searched_properties_norm.intersection(all_properties_norm) and \
                    include_value_norm.issubset(values_norm):
                deviceTypes.append(deviceType)
        except Exception as e:
            print(str(e))
            print("error type:" + deviceType)
    deviceTypes.reverse()
    return deviceTypes

def main():
    """命令行入口函数"""
    import argparse

    parser = argparse.ArgumentParser(description='MIoT设备规格查询工具')
    subparsers = parser.add_subparsers(dest='command', help='可用命令')

    # get_instance 子命令
    get_parser = subparsers.add_parser('get_instance', help='获取设备实例信息')
    get_parser.add_argument('device_type', help='设备类型URN')
    get_parser.add_argument('--no-cache', action='store_false', dest='use_cache',
                          help='不使用缓存，强制从网络获取')

    # find_devices 子命令
    find_parser = subparsers.add_parser('find_devices', help='查找符合条件的设备类型')
    find_parser.add_argument('--properties', nargs='+', help='必须包含的属性列表')
    find_parser.add_argument('--category', help='设备品类过滤')
    find_parser.add_argument('--exclude-properties', nargs='+', help='排除的属性列表')
    find_parser.add_argument('--include-value', nargs='+', help='属性值过滤，格式为"属性名=值"')
    find_parser.add_argument('--main-service-only', action='store_true',
                           help='仅搜索主服务中的属性')

    # get_spec_meta 子命令
    spec_meta_parser = subparsers.add_parser('get_spec_meta', help='获取指定品类的协议规格元数据')
    spec_meta_parser.add_argument('category', help='设备品类，如 air-conditioner, light 等')
    spec_meta_parser.add_argument('--no-cache', action='store_false', dest='use_cache',
                                help='不使用缓存，强制从网络获取')

    # get_device_info 子命令
    device_info_parser = subparsers.add_parser('get_device_info', help='查询设备型号信息（包括子品类、产品名称等）')
    device_info_parser.add_argument('models', nargs='+', help='设备型号列表，如 xhuan.light.wyrz06')
    device_info_parser.add_argument('--no-cache', action='store_false', dest='use_cache',
                                   help='不使用缓存，强制从网络获取')

    args = parser.parse_args()

    if args.command == 'get_instance':
        # 获取设备实例信息
        instance = get_device_instance(args.device_type)
        print(instance)

    elif args.command == 'find_devices':
        # 处理属性值参数
        include_value = {}
        if args.include_value:
            for item in args.include_value:
                if '=' in item:
                    key, value = item.split('=', 1)
                    include_value[key.strip()] = value.strip()

        # 查找设备类型
        devices = find_device_types(
            include_properties=args.properties,
            category=args.category,
            exclude_properties=args.exclude_properties,
            include_value=include_value,
            only_main_service=args.main_service_only
        )
        print("找到的设备类型:")
        for device in devices:
            print(device)

    elif args.command == 'get_spec_meta':
        # 获取协议规格元数据
        try:
            spec_meta = get_spec_meta_by_category(args.category, args.use_cache)
            print(json.dumps(spec_meta, indent=2, ensure_ascii=False))
        except Exception as e:
            print(f"获取协议规格元数据失败: {e}")

    elif args.command == 'get_device_info':
        # 查询设备型号信息
        try:
            device_info = get_device_info(args.models, args.use_cache)
            print(json.dumps(device_info, indent=2, ensure_ascii=False))
        except Exception as e:
            print(f"查询设备型号信息失败: {e}")

    else:
        print("指令错误！")


if __name__ == '__main__':
    # tpes = find_device_types(include_properties=["start_vacuum_room_sweep"], category="vacuum", exclude_properties=["sweep"])
    # for t in tpes:
    #     print(t)
    main()
