"""F2 供应商后台（https://f2.ccmax.club）。和 Citywind、CCMAX2 是同一套后台（11-16 核对过：前端是同一个
index-u5zftT0j.js，/api/auth/admin-login 回同样的报错），直接用 Citywind 的实现；单独一个类型是为了面板上显示 F2、
一键上架里单独一个勾选（11-16 用户要求"新增一个F2平台 和citywind ccmax2是一个系列的"）。
"""

from .citywind import Citywind


class F2(Citywind):
    TYPE = "f2"
    LABEL = "F2"
