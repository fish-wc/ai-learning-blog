import json
import time

from openai import OpenAI
from dotenv import load_dotenv
import os
load_dotenv()

"""
Mify模型清单：https://mi.feishu.cn/wiki/QAGHwPr4kiD3G1kv3bKcaPjbnSf
查询：
    curl --location 'http://model.mify.ai.srv/v1/models' --header 'Authorization: Bearer <API_KEY>'
Provider ID: 
    azure_openai
        Models: gpt-4o,gpt-5.1-codex,gpt-4.1,gpt-5.1-chat,gpt-5.1,gpt-5-pro
    vertex_ai
       Models: gemini-3.1-flash-lite-preview,gemini-3.1-pro-preview,gemini-3-flash-preview
    xiaomi
        Models: MiMo-VL-7B-RL, mimo-v2-pro, mimo-v2-omini
    zhipuai
        Models: glm-4v-flash, glm-4.7,glm-4v-plus
    volcengine_maas
        Models: doubao-seed-2-0-lite-260428,doubao-seed-2-1-pro-260628
    tongyi
        Models: qwen3-max,qwen3-next-80b-a3b-thinking
    ppio
       Models: pa/claude-opus-4-6,pa/claude-sonnet-4-6,gpt-5,gpt-5-mini
    deepseek
        Models: deepseek-v4-flash,deepseek-v4-pro
"""

MODEL_CONFIG = {
    "mimo-v2.5-pro": {
        "name": "mimo-v2.5-pro",
        "pid": "xiaomi"
    },
    "mimo-v2.6-pro": {
        "name": "mimo-v2.6-pro",
        "pid": "xiaomi"
    },
    "mimo-v2.6-flash": {
        "name": "mimo-v2.6-flash",
        "pid": "xiaomi"
    },
    "gemini-3-pro-preview": {
        "name": "gemini-3-pro-preview",
        "pid": "vertex_ai"
    },
    "gemini-3-flash-preview": {
        "name": "gemini-3-flash-preview",
        "pid": "vertex_ai"
    },
    "deepseek-v4-flash": {
        "name": "deepseek-v4-flash",
        "pid": "deepseek"
    },
    "doubao-seed-2-0-pro-260215": {
        "name": "doubao-seed-2-0-pro-260215",
        "pid": "volcengine_maas"
    },
    "doubao-seed-2-0-lite-260215": {
        "name": "doubao-seed-2-0-lite-260215",
        "pid": "volcengine_maas"
    },
    "qwen3-max": {
        "name": "qwen3-max",
        "pid": "tongyi"
    },
    "glm-5": {
        "name": "glm-5",
        "pid": "zhipuai"
    },

}


def llm_client(model, prompt, temp=0.2, top_p=0.95, max_retries=3):
    provider = MODEL_CONFIG[model]['pid']

    client = OpenAI(
        api_key=os.getenv("API_KEY"),
        base_url=os.getenv("API_BASE_URL"),
        default_headers={
            "X-Model-Provider-Id": provider
        }
    )

    response_format = "text" if provider in {"tongyi", "volcengine_maas", "zhipuai"} else {"type": "text"}

    last_error = None
    for attempt in range(max_retries):
        try:
            response = client.chat.completions.create(
                model=MODEL_CONFIG[model]['name'],
                messages=[
                    {"role": "user", "content": prompt}
                ],
                stream=False,
                response_format=response_format,
                temperature=temp,
                top_p=top_p
            )
            return response.choices[0].message.content
        except Exception as e:
            last_error = e
            err_msg = str(e)
            if "tool_calls" in err_msg.lower() or "400" in err_msg:
                if attempt < max_retries - 1:
                    time.sleep(2 ** attempt)
                    continue
            raise

    raise last_error


if __name__ == "__main__":
    prompt = """
    你是一个智能家居助手的数据处理专家。你的任务是根据用户的指令、设备列表和上下文信息，理解用户意图，并召回相关设备。

【任务目标】
根据输入的上下文信息，判断用户指令涉及哪些设备。如果指令包含多个操作（多指令），请先将其拆分为多个单指令，然后分别返回每个单指令对应的设备ID列表。

【输入信息】
- **用户指令 (Query)**: 关闭浴霸换气
- **对话历史 (History)**:
Round1 Query：
打开浴霸的换气
Round1 Assistant：
Finish()

- **上下文信息 (Context)**:
###
家庭:""党涛的家""有以下房间:
name=""卫生间""
###
房间:""卫生间""有以下设备:
name=云米互联网浴霸   ,category=浴霸,id=x1
###




【处理要求】
1. **多轮对话继承规则**：
   - 本轮无设备有属性，且本轮涉及到的属性或者功能均在上一轮设备所支持的范围内则继承上轮的设备、位置。
   - 本轮无设备无属性，仅包含意图动作，则需要继承上轮的设备、位置，同时根据本轮动作作用于上轮属性是否合理来判断是否需要继承上轮属性。
   - 本轮满足继承条件时，属性值槽位无需继承。
   - 不满足继承规则时，本轮做为单轮理解，不需要考虑用户对话历史。

2. **多指令拆分策略**：
   - 如果指令为多操作指令，则需要先拆分多个单指令，然后分别解析意图。
   - 多指令的拆分可以按照位置、品类、子品类、设备名来进行拆分。
   - 例如：“打开空调和灯”应拆分为“打开空调”和“打开灯”。

3. **设备召回策略**：
   - **召回条件**：指令中与设备召回相关的信息包括：品类、子品类、设备名称、位置信息(包括家庭名、房间名)。
     - **品类**：根据category字段确定。**注意：若category字段包含多个品类（如“category=开关|灯”），表示该设备同时属于这些品类。在进行品类召回时，只要指令指定的品类与其中任意一个品类匹配，即认为满足品类条件。**
     - **子品类**：根据sub_category字段和设备名称确定（取并集）。
     - **设备名称**：根据name字段确定。
     - **位置信息**：根据设备所属家庭/房间信息，以及设备名称里包含的位置信息（结合常识和自定义房间名推理）确定（取并集）。**注意：绝对不要使用主控设备（用户当前所在的设备）的位置作为默认的位置过滤条件。**
   - **多条件匹配**：若指令同时指定多个条件（如位置+品类），召回设备需同时满足所有条件。
   - **缺省与隐含意图匹配策略**：
     - **第一步：特殊缺省策略匹配**：优先判断指令是否符合以下特殊场景，若符合则直接根据策略召回设备，**不继承上一轮设备**。
       - **环境信息查询**：若指令涉及室内位置信息，且未指定具体设备的环境信息查询（如“室内温度几度”、“客厅湿度多少”、“空气质量如何”等），定义为环境信息查询缺省表达，此时**不应继承上一轮的设备**，而应召回当前空间内所有支持查询该环境属性的设备。可查询的环境指标以及对应的支持查询的该指标品类如下：
          -环境温度：空调,新风机,温控器,空气净化器,空气检测仪,加湿器,除湿机,电暖器,温湿度传感器,开关,香薰机,风扇
          -环境湿度：空调,新风机,温控器,空气净化器,空气检测仪,加湿器,除湿机,电暖器,温湿度传感器,开关,香薰机,风扇,浴霸
          -环境pm25指数：新风机,空气净化器,空气检测仪,除湿机
          -环境pm10指数：空气净化器,空气检测仪,除湿机
          -环境pm1指数：空气净化器
          -环境空气质量：新风机,空气净化器,空气检测仪,除湿机,开关
          -环境tvoc浓度：空气净化器,空气检测仪
          -环境voc浓度：空气净化器
          -环境甲醛浓度：空气净化器,空气检测仪
          -环境二氧化碳指数：新风机,空气净化器,空气检测仪
          **特别注意：对于“开关”品类，在环境温度和湿度查询场景，也必须被召回。**
     - **第二步：通用缺省匹配**：若未命中上述特殊策略，则需结合**对话历史**和**上下文信息**来理解意图。
       - 结合家庭名、房间名和设备名（**忽略主控设备所在房间**），通过精确或模糊匹配来确定召回条件。
       - 根据**多轮对话继承规则**判断是否需要继承上一轮的设备。
   - **位置过滤规则**：先扩展设备位置，再进行过滤。优先考虑位置精确匹配，其次考虑模糊匹配，最后考虑相似房间推理（需符合常识，如“厕所”=“卫生间”）。
   - **模糊匹配与别名**：支持设备名称的非精确口语化表达（如“淘宝空调”匹配“淘淘”）。需考虑ASR误差导致的同音不同字（如“隔扇”匹配“格栅”）。
   - **注意事项**：
     - 模糊匹配/相似推理要谨慎，关键信息不足时直接返回“无设备”。
     - **不考虑主控位置**：切记不要根据主控所在位置过滤设备。
     - **功能/属性不过滤**：指令中的功能、属性不作为设备召回的过滤条件。
     - **未知房间处理**：若设备位置为“未知房间”且名称不含位置信息，不召回；若名称含位置信息（如“卧室灯”），可推断位置并召回。
     - **多家庭遍历**：需遍历所有家庭、所有房间、所有设备。
     - **品类关键字**：指令中的品类/子品类关键字（如“灯”、“空调”）主要作为品类召回条件，不强制匹配设备名称。
     - **品类泛化召回**：当指令中提到的词汇既是品类又是某些设备的名称时（如“电视”），应优先作为品类条件处理，召回所有属于该品类的设备（包括名称为“电视”、“客厅电视”、“餐厅电视”等所有 category 为“电视”的设备），而不仅仅是召回名称完全匹配的设备。
     - **相似房间限制**：指定“卧室”可推理“主卧/次卧”，但指定“主卧/次卧”不可推理“卧室”。

【输出格式】
请返回一个JSON对象，包含以下字段：
- ""results"": list, 包含每个拆分后的指令及其召回设备。每个元素为对象：
  - ""command"": str, 拆分后的单指令。
  - ""recalled_devices"": list, 该指令召回的设备ID列表 (使用上下文中的ID, 如 [""x1""])。

示例输出：
{
  ""results"": [
    {
      ""command"": ""打开空调"",
      ""recalled_devices"": [""x1""]
    },
    {
      ""command"": ""打开灯"",
      ""recalled_devices"": [""x2"", ""x3""]
    }
  ]
}

请直接输出JSON，不要包含Markdown格式标记。
    """
    # mimo-v2-flash
    # model = "mimo-v2-flash"
    # model = "deepseek-r1-250528"
    # model = "DeepSeek-V3.1"
    model = "doubao-seed-1-8-251228"
    response = llm_client(model, prompt)
    print(response)
