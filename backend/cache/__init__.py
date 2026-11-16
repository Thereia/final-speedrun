"""缓存层。

约定：Redis key 的拼写只在 `cache.keys` 里定义，业务代码一律从这里 import，
不要手写 "docs:xxx" 之类的字符串——同一个 key 在两处拼出两种形状，读写就永远对不上。
"""
