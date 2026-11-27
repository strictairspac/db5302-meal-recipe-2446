from enum import StrEnum


class Role(StrEnum):
    OPERATOR = 'operator'
    REVIEWER = 'reviewer'
    VIEWER = 'viewer'


class Status(StrEnum):
    QUEUED = 'queued'
    RUNNING = 'running'
    COMPLETE = 'complete'
    FAILED = 'failed'


class StorageMode(StrEnum):
    # 旧存法：业务输入整体存在 business_cases.payload 一个 JSON 里。
    LEGACY = 'legacy'
    # 双写：新档同时写旧 JSON 与拆分明细；核对两套存法的展算结果。
    DUAL = 'dual'
    # 新存法：停用旧数据，读取与展算只走拆分明细，旧表保留以便回退。
    NEW = 'new'


# 允许的模式切换路径。停用旧数据前必须先进入双写、回填并核对一致；
# 任一步试切换失败都可退回 legacy，试用时录的新档因双写保留了旧 JSON 而不受影响。
STORAGE_TRANSITIONS = {
    StorageMode.LEGACY: {StorageMode.DUAL},
    StorageMode.DUAL: {StorageMode.NEW, StorageMode.LEGACY},
    StorageMode.NEW: {StorageMode.LEGACY},
}
