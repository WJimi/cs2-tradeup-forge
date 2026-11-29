"""交互层：shell 是唯一带交互循环的入口（经 src/shell.py 垫片启动）。

依赖方向：app → services → domain / catalog / adapters / store。
已知例外：services/watch.py 与 services/probe.py 反向 import app.shell，
复用它的配置读写与渲染（二者是 shell 的伴随工具；shell 对它们是
函数内延迟导入，模块级无循环）。
"""
