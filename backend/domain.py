"""领域状态词表：消息终态与运行终态。

这些词同时出现在三处——存储层（列值）、执行器（写运行记录）、接口层（返回给
前端）——所以放在一个不属于任何一层的模块里，谁都可以依赖它，谁都不能改它的
语义。放进 storage 会让执行器为了一个字符串去依赖数据库适配层，方向就反了。
"""

MESSAGE_STATUS_OK = "ok"
MESSAGE_STATUS_FAILED = "failed"
MESSAGE_STATUS_INTERRUPTED = "interrupted"

# 文件用途：课件走向量检索；试卷/作业只存原文，由 read_document 工具读取
FILE_CATEGORY_MATERIAL = "material"
FILE_CATEGORY_EXAM = "exam"

RUN_STATUS_COMPLETED = "completed"
RUN_STATUS_FAILED = "failed"
RUN_STATUS_INTERRUPTED = "interrupted"
