"""CCMAX2 供应商后台（http://47.89.254.216:38080）。和 Citywind 是同一套后台，界面、接口、字段都一样
（2026-10-30「ccmax2.har」逐个接口对过），直接用 Citywind 的实现；单独一个类型是为了面板上显示 CCMAX2、
一键上架里单独一个勾选（10-30 用户要求"把这个平台对接进来，命名 CCMAX2"）。

和 Citywind 的差别都由 Citywind 类按接口返回自动处理（见 docs/platforms/citywind.md「同一套后台的其它平台」）：
- 供应商能看策略，上架时把默认模板的四个限额一起发；
- 分组有「蒸馏1」「coding1」，上架放进全部可选分组。
"""

from .citywind import Citywind


class Ccmax2(Citywind):
    TYPE = "ccmax2"
    LABEL = "CCMAX2"
