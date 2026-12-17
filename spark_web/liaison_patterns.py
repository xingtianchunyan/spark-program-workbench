"""Editorial abstractions of individual public xingtianchunyan replies.

Keys are Talk topic/floor in the shipped index. Each entry identifies ONE
specific use of that reply, not every outcome supported by its template.
The two example fragments are newly written, interchangeable language
variants. They deliberately omit identities, decisions and business terms.
"""
from typing import NamedTuple


class Pattern(NamedTuple):
    matter: str
    outcome: str
    language: str
    en: str
    zh: str
    decision: str = ""


PATTERNS = {
    # Application. Program-rendered grant notices use the scope only.
    "11041/2": Pattern("application", "deferred", "en",
        "The direction is clear. What would let [user] try [specific step]?",
        "方向已经比较清楚了，委员会还想了解，[用户] 怎么实际体验 [具体环节]？"),
    "10807/6": Pattern("application", "deferred", "en",
        "Your update addresses [earlier point]. Could you clarify [remaining question]?",
        "这次更新已经说明了 [前一个问题]，关于 [未明确之处]，还想请你具体说说。"),
    "10998/2": Pattern("application", "rejected", "en",
        "We recognize [specific need]. Our concern is [specific limitation and its effect].",
        "委员会认可 [具体需求]。我们顾虑的是 [具体限制及影响]。"),
    "11151/2": Pattern("application", "rejected", "en",
        "While [improvement] helps with [step], [remaining difficulty] still affects [user].",
        "虽然 [改进] 让 [某一步] 更方便了，但 [用户] 仍然要面对 [具体困难]。"),

    # Progress. A friendly response to good news must not become a reminder.
    "10448/14": Pattern("progress", "follow_up", "en",
        "It’s good to see [specific progress]. Keep it up!",
        "很高兴看到 [具体进展]，继续保持！", "肯定与鼓励"),
    "10008/28": Pattern("progress", "follow_up", "zh",
        "We especially appreciate [concrete effort] in this update.",
        "这次更新中，尤其值得肯定的是 [具体工作]。", "肯定与鼓励"),
    "10997/12": Pattern("progress", "follow_up", "zh",
        "How is [next step] going? Has anything been getting in the way?",
        "上次你提到 [具体进展]，最近 [下一步] 还顺利吗？有没有遇到什么困难？", "提醒更新"),
    "10448/11": Pattern("progress", "follow_up", "en",
        "We wanted to check in and see how [work] is coming along.",
        "想问问 [具体工作] 最近进展如何。", "提醒更新"),
    "10212/33": Pattern("progress", "follow_up", "en",
        "In your last update you mentioned [progress]. How have things gone since then?",
        "上次你提到 [进展]，后来怎么样了？", "提醒更新"),
    "9995/22": Pattern("progress", "follow_up", "zh",
        "On your question about [topic], [confirmed answer].",
        "关于你提到的 [问题]，目前 [已确认的答复]。", "回应问题"),
    "10807/15": Pattern("process", "confirmed", "en",
        "Regarding [preference], [current arrangement].",
        "关于你希望的 [沟通方式]，目前的安排是 [已确认安排]。"),
    "10131/8": Pattern("process", "follow_up", "both",
        "Could you let us know [one missing detail] here?",
        "麻烦在本帖说一下 [尚需确认的细节]。"),
    "10997/8": Pattern("technical", "follow_up", "zh",
        "We noticed [observation] at [step]. Could you clarify [specific point]?",
        "在 [操作环节]，我们注意到 [现象]，想了解一下 [具体问题]。"),

    # Verification and funding are independent. The video request in 11041/13
    # was made BEFORE a funding decision. It is not evidence of approval.
    "10008/36": Pattern("milestone", "approved", "both",
        "It’s good to see [delivered feature], especially [specific result].",
        "很高兴看到 [已交付内容]，特别是 [具体成果]。"),
    "10098/25": Pattern("milestone", "follow_up", "zh",
        "The current version focuses on [focus]. How does this fit with [original aim]?",
        "这次的成果更侧重 [具体方向]。关于它和 [原定目标] 的关系，想再和你沟通一下。"),
    "11041/13": Pattern("milestone", "deferred", "en",
        "It’s difficult to verify [step] independently. Could you show [agreed evidence]?",
        "目前 [环节] 很难独立核验，能否通过 [约定方式] 展示一下？"),
    "10008/43": Pattern("funding", "approved", "both",
        "Thank you for the update on [work covered by the request].",
        "感谢你更新 [本期工作] 的进展。"),
    "10131/17": Pattern("funding", "deferred", "zh",
        "The main difficulty for [user] is [specific gap]. [Agreed evidence] would clarify this.",
        "对 [用户] 来说，目前的困难是 [具体缺口]，可以通过 [已约定材料] 来核对。"),
    "10212/26": Pattern("change", "approved", "en",
        "Regarding the change from [original scope] to [agreed scope], [confirmed qualification].",
        "关于你希望从 [原范围] 调整到 [新范围] 的申请，[已确认的限定]。"),

    # Completion. A delivery gap, an unresolved UI interaction and an
    # invitation to discuss a suggestion call for different language.
    "10448/20": Pattern("completion", "deferred", "zh",
        "We appreciate [work so far]. With the current version, [specific difficulty] still affects [user].",
        "委员会认可你在 [具体工作] 上的投入。从目前的版本来看，[用户] 在 [具体环节] 还会遇到 [实际困难]。"),
    "10448/22": Pattern("completion", "deferred", "en",
        "What we had in mind with [suggestion] was [specific aim].",
        "我们提出 [建议]，是希望 [具体目的]。"),
    "10045/25": Pattern("completion", "deferred", "en",
        "Regarding [item], could you share [agreed material] so [user] can [verify the result]?",
        "关于 [交付项]，麻烦你补充 [已约定材料]，方便 [使用者] 核对 [结果]。"),
    "10644/45": Pattern("completion", "follow_up", "zh",
        "When we tried [step], [observed result] kept us from checking [item].",
        "我们尝试 [操作] 时遇到了 [现象]，因此还没能核实 [具体内容]。"),
    "10448/30": Pattern("completion", "completed", "zh",
        "We appreciate your persistence with [specific challenge].",
        "感谢你在 [具体困难] 上一直以来的坚持！"),
    # Both public notices are about stopping funding, not shutting down
    # the software or forum topic. Only the reasoning structure is reusable.
    "10131/19": Pattern("closure", "closed", "zh",
        "The agreed scope covered [item]. The material provided shows [verified gap].",
        "按照当初的约定，[交付项] 应当 [目标]。从提交的材料来看，[核实的差距]。"),
    "10487/30": Pattern("closure", "closed", "en",
        "For [agreed deliverable], the issue identified during review was [specific finding].",
        "对于原定的 [交付项]，委员会在核验中发现了 [具体问题]。"),
}
