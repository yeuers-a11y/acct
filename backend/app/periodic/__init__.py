"""周期记账 —— 从前是一个插件（``plugins/com.cwq.periodic``），2026-11-22 内化。

* :mod:`app.periodic.ctx` —— 宿主原生能力上下文（插件 SDK 壳的替代品）；
* :mod:`app.periodic.access` —— 「保留显式授权」那条路（``periodic_access`` 表）；
* :mod:`app.periodic.service` —— 业务代码（规则、执行、摊销），一行没改；
* :mod:`app.periodic.api` —— 路由（从前挂在 ``/api/plugins/com.cwq.periodic``）。
"""
