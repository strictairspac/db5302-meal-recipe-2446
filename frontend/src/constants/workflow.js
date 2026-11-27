export const roleLabels = {operator:'经办员', reviewer:'复核员', viewer:'观察员'};
export const statusLabels = {queued:'排队中', running:'执行中', complete:'已完成', failed:'执行失败'};
export const storageModeLabels = {
  legacy:'旧存法 · JSON 单表',
  dual:'双写核对中 · 新旧并行',
  new:'新存法 · 拆分明细（旧数据已停用）',
};
export const storageModeHints = {
  legacy:'菜单、配方、投料关系和原料仍整体存在档案 JSON 里。可进入双写开始迁移。',
  dual:'新档同时写入旧 JSON 与拆分明细。回填历史档案并核对路径、包数一致后，可停用旧数据；核对异常可随时退回旧存法。',
  new:'录档、查档与展算只走拆分明细，旧表保留用于回退。试切换有问题可退回旧存法，试用期间录的新档按原编号仍可查。',
};
