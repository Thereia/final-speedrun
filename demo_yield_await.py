"""
【核心语法演示】yield 和 await 的执行顺序

这个程序演示：
1. async def - 定义异步函数
2. await - 等待异步操作完成（不阻塞线程）
3. yield - 暂停函数，把值交给调用方，等调用方用完再恢复
4. async with - 异步版 try-with-resources，自动清理资源
"""
import asyncio
from contextlib import asynccontextmanager


# ============ 第一部分：await 的作用 ============
async def slow_operation(name: str, value: int):
    """
    【语法点1：async def】
    定义一个异步函数，里面可以用 await
    
    【语法点2：await】
    await asyncio.sleep(0.5) 会暂停这个函数 0.5 秒，
    但**不阻塞线程**，Python 可以去执行其他任务
    """
    print(f"  [{name}] 开始异步操作，值={value}")
    await asyncio.sleep(0.5)  # ← await：等这个操作完成，期间可以让其他协程跑
    result = value * 2
    print(f"  [{name}] 异步操作完成，结果={result}")
    return result


# ============ 第二部分：yield 的作用 ============
@asynccontextmanager  # ← 这个装饰器让 get_resource 可以用在 async with 里
async def get_resource():
    """
    【语法点3：yield】
    执行到 yield 时，函数**暂停**，把值交给 async with 块，
    等 with 块执行完，函数从 yield 后面**恢复**继续执行
    
    这模拟了你的 get_session()：
    - 获取资源（数据库连接）
    - yield 把资源交给调用方用
    - 调用方用完后，自动提交/回滚/关闭
    """
    print("1. get_resource: 开始获取资源")
    
    # 模拟从连接池异步获取资源（对应：从 async_session_maker 取连接）
    resource_id = await slow_operation("获取资源", 100)
    
    print("2. get_resource: 资源获取完成，准备 yield")
    
    try:
        # ====== 【关键】yield 在这里暂停 ======
        yield resource_id  
        # ↑ 函数在这里停住，把 resource_id 交给 async with 块
        # ↓ 等 async with 块执行完，从这里恢复
        
        print("5. get_resource: 调用方用完了，准备提交")
        await slow_operation("提交资源", resource_id)  # ← 对应：session.commit()
        print("6. get_resource: 提交完成")
        
    except Exception as e:
        print(f"5. get_resource: 出错了！{e}")
        await slow_operation("回滚资源", resource_id)  # ← 对应：session.rollback()
        raise
    
    finally:
        print("7. get_resource: 无论如何，关闭资源")  # ← 对应：session.close()


# ============ 第三部分：async with 的作用 ============
async def main():
    """
    【语法点4：async with ... as】
    进入 with 块时，get_resource() 执行到 yield，把值赋给 res
    退出 with 块时，get_resource() 从 yield 后恢复，执行清理代码
    
    这模拟了你将来写的 API 函数：
    async with get_session() as session:
        await session.execute(sql)
    """
    print("=== 开始执行 ===\n")
    
    # ====== 【关键】async with 触发 yield ======
    async with get_resource() as res:  
        # ↑ 进入这行时：
        #   1. 调用 get_resource()
        #   2. get_resource 执行到 yield resource_id
        #   3. resource_id 赋值给 res
        #   4. get_resource **暂停**在 yield 那行
        
        print(f"3. main: 拿到资源 res={res}，开始业务逻辑")
        
        # 模拟执行两个数据库操作（对应：session.execute(sql)）
        result1 = await slow_operation("业务操作1", res)
        result2 = await slow_operation("业务操作2", result1)
        
        print(f"4. main: 业务逻辑完成，最终结果={result2}")
    
    # ↑ 退出 with 块时：
    #   1. get_resource() 从 yield 后**恢复**
    #   2. 执行 try 的剩余部分（提交）
    #   3. 执行 finally（关闭）
    
    print("\n8. main: 退出 with 块，全部完成")
    print("\n=== 执行结束 ===")


if __name__ == "__main__":
    asyncio.run(main())
