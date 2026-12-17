"""One vocabulary for the site, sidebar, live votes and minutes."""
SCENES = {
    "progress": ["肯定与鼓励", "提醒更新", "回应问题", "暂无沟通", "关停项目"],
    "milestone": ["通过评审", "待补充说明", "关停并部分拨款", "关停且不再拨款"],
    "final": ["通过并结项", "部分通过并结项", "待补充说明", "关停并部分拨款", "关停且不再拨款"],
}
BALLOTS = {value: value for choices in SCENES.values() for value in choices}
COMMUNICATION = frozenset(SCENES["progress"][:-1])
SETTLEMENT = ("通过并结项", "部分通过并结项")
