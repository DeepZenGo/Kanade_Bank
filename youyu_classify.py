"""Unified category taxonomy, alias normalization, and deterministic classifier for Youyu.

Zero third-party dependencies. Shared by CLI, MCP, Skill references, and local Web UI
so every entry point uses the exact same canonical categories, aliases, and rule engine.
"""

import re


CATEGORY_SOURCES = (
    "manual",
    "user_explicit",
    "learned_rule",
    "builtin_rule",
    "ai_inferred",
    "fallback",
)

RULE_MATCH_TYPES = (
    "merchant_exact",
    "merchant_contains",
    "keyword",
    "regex",
)

MAX_TAGS = 10
MAX_TAG_LEN = 24
MAX_REGEX_LEN = 120
MAX_REGEX_UNBOUNDED_QUANTIFIERS = 4
MAX_REGEX_INPUT_MERCHANT_LEN = 2000
MAX_REGEX_INPUT_TEXT_LEN = 4000

DEFAULT_TAXONOMY = {
    "expense": [
        {
            "category": "餐饮",
            "subcategories": ["正餐堂食", "外卖", "咖啡饮品", "早餐", "零食水果", "聚餐酒水", "买菜食材"],
            "aliases": ["吃饭", "饮食", "餐饮美食", "早饭", "早餐", "午饭", "午餐", "晚饭", "晚餐", "夜宵", "外卖", "咖啡", "奶茶", "饮料", "水果", "零食", "买菜", "聚餐"],
        },
        {
            "category": "交通",
            "subcategories": ["公交地铁", "打车网约车", "共享单车", "火车机票", "加油停车", "汽车养护"],
            "aliases": ["出行", "通勤", "打车", "网约车", "地铁", "公交", "高铁", "火车", "机票", "加油", "停车"],
        },
        {
            "category": "购物",
            "subcategories": ["服饰鞋包", "数码电子", "美妆护肤", "家居家电", "运动户外", "网购综合"],
            "aliases": ["网购", "买衣服", "服饰", "鞋包", "数码", "电子产品", "家电", "美妆", "护肤"],
        },
        {
            "category": "日用",
            "subcategories": ["日化洗护", "商超百货", "居家耗品", "快递物流"],
            "aliases": ["日常", "日用品", "生活用品", "超市", "商超", "百货", "快递"],
        },
        {
            "category": "居住",
            "subcategories": ["房租房贷", "水电燃气", "物业暖气", "宽带网络", "维修家政"],
            "aliases": ["房租", "房贷", "住房", "租房", "水电", "水电煤", "燃气", "物业", "宽带", "家政"],
        },
        {
            "category": "通讯订阅",
            "subcategories": ["手机话费", "会员订阅", "云服务软件", "AI工具"],
            "aliases": ["通讯", "话费", "流量", "会员", "订阅", "软件", "云服务", "AI工具"],
        },
        {
            "category": "娱乐",
            "subcategories": ["电影演出", "游戏充值", "旅游度假", "运动健身", "休闲玩乐"],
            "aliases": ["影音", "电影", "演出", "游戏", "旅游", "度假", "健身", "运动", "休闲", "玩乐"],
        },
        {
            "category": "医疗",
            "subcategories": ["门诊挂号", "药品保健", "体检牙科", "医疗保险"],
            "aliases": ["看病", "医院", "买药", "医药", "药品", "健康", "体检", "牙科"],
        },
        {
            "category": "学习",
            "subcategories": ["书籍资料", "课程培训", "考试报名", "文具工具"],
            "aliases": ["教育", "买书", "图书", "书籍", "课程", "培训", "考证", "知识付费", "文具"],
        },
        {
            "category": "人情",
            "subcategories": ["请客送礼", "红包礼金", "孝敬长辈", "公益捐赠"],
            "aliases": ["社交", "请客", "送礼", "礼物", "红包", "随礼", "份子钱", "公益"],
        },
        {
            "category": "宠物",
            "subcategories": ["宠物口粮", "宠物用品", "宠物医疗", "宠物洗护"],
            "aliases": ["养宠", "猫粮", "狗粮", "宠物医院"],
        },
        {
            "category": "其他",
            "subcategories": ["待分类", "手续费税费", "杂项支出"],
            "aliases": ["杂项", "其他支出", "未分类", "待分类"],
        },
    ],
    "income": [
        {
            "category": "工资",
            "subcategories": ["月薪", "加班费", "补贴津贴"],
            "aliases": ["薪资", "月薪", "发工资", "基本工资", "津贴"],
        },
        {
            "category": "奖金",
            "subcategories": ["绩效奖金", "年终奖", "项目奖"],
            "aliases": ["年终奖", "绩效", "项目奖金", "提成"],
        },
        {
            "category": "兼职",
            "subcategories": ["副业外包", "稿费咨询", "二手闲置"],
            "aliases": ["副业", "外包", "稿费", "二手", "闲鱼"],
        },
        {
            "category": "退款/AA",
            "subcategories": ["购物退款", "朋友AA", "报销入账", "退税"],
            "aliases": ["退款", "aa", "朋友aa", "AA返款", "报销", "退税"],
        },
        {
            "category": "理财",
            "subcategories": ["利息分红", "基金股票收益", "房租收入"],
            "aliases": ["利息", "分红", "投资收益", "理财收益", "股息"],
        },
        {
            "category": "其他收入",
            "subcategories": ["红包礼金", "中奖返现", "杂项收入"],
            "aliases": ["收红包", "返现", "其他", "杂项收入"],
        },
    ],
}

CATEGORY_ALIASES = {
    "expense": {
        "吃饭": ("餐饮", "正餐堂食"),
        "饮食": ("餐饮", ""),
        "餐饮美食": ("餐饮", ""),
        "早饭": ("餐饮", "早餐"),
        "早餐": ("餐饮", "早餐"),
        "午饭": ("餐饮", "正餐堂食"),
        "午餐": ("餐饮", "正餐堂食"),
        "晚饭": ("餐饮", "正餐堂食"),
        "晚餐": ("餐饮", "正餐堂食"),
        "夜宵": ("餐饮", "正餐堂食"),
        "外卖": ("餐饮", "外卖"),
        "咖啡": ("餐饮", "咖啡饮品"),
        "奶茶": ("餐饮", "咖啡饮品"),
        "饮料": ("餐饮", "咖啡饮品"),
        "饮品": ("餐饮", "咖啡饮品"),
        "水果": ("餐饮", "零食水果"),
        "零食": ("餐饮", "零食水果"),
        "买菜": ("餐饮", "买菜食材"),
        "聚餐": ("餐饮", "聚餐酒水"),
        "出行": ("交通", ""),
        "通勤": ("交通", "公交地铁"),
        "打车": ("交通", "打车网约车"),
        "网约车": ("交通", "打车网约车"),
        "地铁": ("交通", "公交地铁"),
        "公交": ("交通", "公交地铁"),
        "高铁": ("交通", "火车机票"),
        "火车": ("交通", "火车机票"),
        "机票": ("交通", "火车机票"),
        "加油": ("交通", "加油停车"),
        "停车": ("交通", "加油停车"),
        "网购": ("购物", "网购综合"),
        "买衣服": ("购物", "服饰鞋包"),
        "服饰": ("购物", "服饰鞋包"),
        "鞋包": ("购物", "服饰鞋包"),
        "数码": ("购物", "数码电子"),
        "电子产品": ("购物", "数码电子"),
        "家电": ("购物", "家居家电"),
        "美妆": ("购物", "美妆护肤"),
        "护肤": ("购物", "美妆护肤"),
        "日常": ("日用", ""),
        "日用品": ("日用", "居家耗品"),
        "生活用品": ("日用", "居家耗品"),
        "超市": ("日用", "商超百货"),
        "商超": ("日用", "商超百货"),
        "百货": ("日用", "商超百货"),
        "快递": ("日用", "快递物流"),
        "房租": ("居住", "房租房贷"),
        "房贷": ("居住", "房租房贷"),
        "住房": ("居住", ""),
        "租房": ("居住", "房租房贷"),
        "水电": ("居住", "水电燃气"),
        "水电煤": ("居住", "水电燃气"),
        "燃气": ("居住", "水电燃气"),
        "物业": ("居住", "物业暖气"),
        "宽带": ("居住", "宽带网络"),
        "家政": ("居住", "维修家政"),
        "通讯": ("通讯订阅", "手机话费"),
        "话费": ("通讯订阅", "手机话费"),
        "流量": ("通讯订阅", "手机话费"),
        "会员": ("通讯订阅", "会员订阅"),
        "订阅": ("通讯订阅", "会员订阅"),
        "软件": ("通讯订阅", "云服务软件"),
        "云服务": ("通讯订阅", "云服务软件"),
        "ai工具": ("通讯订阅", "AI工具"),
        "影音": ("娱乐", "电影演出"),
        "电影": ("娱乐", "电影演出"),
        "演出": ("娱乐", "电影演出"),
        "游戏": ("娱乐", "游戏充值"),
        "旅游": ("娱乐", "旅游度假"),
        "度假": ("娱乐", "旅游度假"),
        "健身": ("娱乐", "运动健身"),
        "运动": ("娱乐", "运动健身"),
        "休闲": ("娱乐", "休闲玩乐"),
        "玩乐": ("娱乐", "休闲玩乐"),
        "看病": ("医疗", "门诊挂号"),
        "医院": ("医疗", "门诊挂号"),
        "买药": ("医疗", "药品保健"),
        "医药": ("医疗", "药品保健"),
        "药品": ("医疗", "药品保健"),
        "健康": ("医疗", ""),
        "体检": ("医疗", "体检牙科"),
        "牙科": ("医疗", "体检牙科"),
        "教育": ("学习", ""),
        "买书": ("学习", "书籍资料"),
        "图书": ("学习", "书籍资料"),
        "书籍": ("学习", "书籍资料"),
        "课程": ("学习", "课程培训"),
        "培训": ("学习", "课程培训"),
        "考证": ("学习", "考试报名"),
        "知识付费": ("学习", "课程培训"),
        "文具": ("学习", "文具工具"),
        "社交": ("人情", "请客送礼"),
        "请客": ("人情", "请客送礼"),
        "送礼": ("人情", "请客送礼"),
        "礼物": ("人情", "请客送礼"),
        "红包": ("人情", "红包礼金"),
        "随礼": ("人情", "红包礼金"),
        "份子钱": ("人情", "红包礼金"),
        "公益": ("人情", "公益捐赠"),
        "养宠": ("宠物", ""),
        "猫粮": ("宠物", "宠物口粮"),
        "狗粮": ("宠物", "宠物口粮"),
        "宠物医院": ("宠物", "宠物医疗"),
        "杂项": ("其他", "杂项支出"),
        "其他支出": ("其他", "杂项支出"),
        "未分类": ("其他", "待分类"),
        "待分类": ("其他", "待分类"),
    },
    "income": {
        "薪资": ("工资", "月薪"),
        "月薪": ("工资", "月薪"),
        "发工资": ("工资", "月薪"),
        "基本工资": ("工资", "月薪"),
        "津贴": ("工资", "补贴津贴"),
        "年终奖": ("奖金", "年终奖"),
        "绩效": ("奖金", "绩效奖金"),
        "项目奖金": ("奖金", "项目奖"),
        "提成": ("奖金", "绩效奖金"),
        "副业": ("兼职", "副业外包"),
        "外包": ("兼职", "副业外包"),
        "稿费": ("兼职", "稿费咨询"),
        "二手": ("兼职", "二手闲置"),
        "闲鱼": ("兼职", "二手闲置"),
        "退款": ("退款/AA", "购物退款"),
        "aa": ("退款/AA", "朋友AA"),
        "朋友aa": ("退款/AA", "朋友AA"),
        "aa返款": ("退款/AA", "朋友AA"),
        "报销": ("退款/AA", "报销入账"),
        "退税": ("退款/AA", "退税"),
        "利息": ("理财", "利息分红"),
        "分红": ("理财", "利息分红"),
        "投资收益": ("理财", "基金股票收益"),
        "理财收益": ("理财", "基金股票收益"),
        "股息": ("理财", "利息分红"),
        "收红包": ("其他收入", "红包礼金"),
        "返现": ("其他收入", "中奖返现"),
        "其他": ("其他收入", "杂项收入"),
        "杂项收入": ("其他收入", "杂项收入"),
    },
}

PAYMENT_METHODS = (
    "微信",
    "支付宝",
    "信用卡",
    "储蓄卡",
    "花呗",
    "白条",
    "现金",
    "Apple Pay",
    "云闪付",
    "数字人民币",
)

PAYMENT_METHOD_ALIASES = {
    "wx": "微信",
    "wechat": "微信",
    "微信支付": "微信",
    "微信零钱": "微信",
    "零钱": "微信",
    "零钱通": "微信",
    "zfb": "支付宝",
    "alipay": "支付宝",
    "余额宝": "支付宝",
    "credit": "信用卡",
    "信用卡支付": "信用卡",
    "借记卡": "储蓄卡",
    "银行卡": "储蓄卡",
    "工资卡": "储蓄卡",
    "debit": "储蓄卡",
    "蚂蚁花呗": "花呗",
    "京东白条": "白条",
    "cash": "现金",
    "applepay": "Apple Pay",
    "apple pay": "Apple Pay",
    "苹果支付": "Apple Pay",
    "unionpay": "云闪付",
    "数字人名币": "数字人民币",
    "ecny": "数字人民币",
    "e-cny": "数字人民币",
}

# Built-in rules: (kind, category, subcategory, specificity, keywords)
# specificity="high" represents vertical merchants or explicit item/purpose keywords.
# specificity="low" represents general marketplaces (e.g. Taobao/JD) that yield to AI semantic inference.
_BUILTIN_RULE_SPECS = (
    # --- Expense: High Specificity (Vertical Merchants & Explicit Purposes) ---
    ("expense", "餐饮", "咖啡饮品", "high", (
        "瑞幸", "luckin", "星巴克", "starbucks", "库迪", "霸王茶姬", "喜茶", "奈雪", "蜜雪冰城",
        "茶百道", "古茗", "一点点", "沪上阿姨", "manner", "seesaw", "m stand", "tims",
        "咖啡", "奶茶", "拿铁", "美式", "生椰", "果茶", "柠檬茶", "星冰乐", "下午茶",
    )),
    ("expense", "餐饮", "外卖", "high", (
        "美团外卖", "饿了么", "京东外卖", "点外卖", "外卖",
    )),
    ("expense", "餐饮", "早餐", "high", (
        "早饭", "早餐", "豆浆", "油条", "包子", "煎饼", "三明治", "面包店", "好利来", "巴黎贝甜",
    )),
    ("expense", "餐饮", "买菜食材", "high", (
        "盒马", "叮咚买菜", "朴朴", "小象超市", "菜市场", "买菜", "生鲜", "蔬菜", "猪肉", "牛肉", "鸡蛋", "食材",
    )),
    ("expense", "餐饮", "零食水果", "high", (
        "百果园", "鲜丰水果", "良品铺子", "三只松鼠", "来伊份", "零食很忙", "水果", "零食", "薯片", "冰淇淋", "蛋糕", "甜品",
    )),
    ("expense", "餐饮", "聚餐酒水", "high", (
        "聚餐", "海底捞", "烧烤", "烤肉", "火锅", "日料", "烤鱼", "小龙虾", "啤酒", "白酒", "红酒", "请吃饭", "约饭",
    )),
    ("expense", "餐饮", "正餐堂食", "high", (
        "麦当劳", "肯德基", "kfc", "汉堡王", "必胜客", "萨莉亚", "西贝", "米村拌饭", "老乡鸡",
        "乡村基", "大米先生", "沙县", "兰州拉面", "麻辣烫", "杨国福", "张亮", "吉野家", "食其家",
        "午饭", "午餐", "晚饭", "晚餐", "夜宵", "食堂", "工作餐", "快餐", "拉面", "盖浇饭", "炒菜", "吃饭", "干饭",
    )),

    ("expense", "交通", "打车网约车", "high", (
        "滴滴", "高德打车", "曹操出行", "t3出行", "享道出行", "花小猪", "首汽约车", "uber",
        "打车", "网约车", "出租车", "的士", "顺风车",
    )),
    ("expense", "交通", "公交地铁", "high", (
        "地铁", "公交", "通卡", "交通卡", "羊城通", "深圳通", "市政交通一卡通", "乘车码", "通勤月票", "月票",
    )),
    ("expense", "交通", "共享单车", "high", (
        "哈啰单车", "青桔单车", "美团单车", "共享单车", "骑车", "单车月卡",
    )),
    ("expense", "交通", "火车机票", "high", (
        "12306", "铁路", "高铁", "动车", "火车票", "机票", "南航", "国航", "东航", "海航", "春秋航空", "航旅",
    )),
    ("expense", "交通", "加油停车", "high", (
        "中石化", "中石油", "加油站", "加油", "充电桩", "特来电", "星星充电", "停车费", "停车场", "高速费", "过路费", "etc",
    )),
    ("expense", "交通", "汽车养护", "high", (
        "洗车", "保养", "途虎", "4s店", "修车", "车险", "换胎",
    )),

    ("expense", "宠物", "宠物医疗", "high", (
        "宠物医院", "宠物看病", "宠物驱虫", "猫驱虫", "狗驱虫", "宠物疫苗", "宠物体检", "绝育",
    )),
    ("expense", "宠物", "宠物口粮", "high", (
        "猫粮", "狗粮", "猫罐头", "狗罐头", "猫条", "冻干", "宠物零食",
    )),
    ("expense", "宠物", "宠物洗护", "high", (
        "宠物洗澡", "宠物美容", "宠物寄养",
    )),
    ("expense", "宠物", "宠物用品", "high", (
        "猫砂", "猫抓板", "猫爬架", "牵引绳", "宠物用品",
    )),

    ("expense", "居住", "房租房贷", "high", (
        "房租", "租房", "房贷", "自如", "链家", "贝壳", "泊寓", "冠寓", "按揭",
    )),
    ("expense", "居住", "水电燃气", "high", (
        "电费", "水费", "燃气费", "煤气费", "水电费", "水电煤", "国家电网", "南方电网",
    )),
    ("expense", "居住", "物业暖气", "high", (
        "物业费", "取暖费", "暖气费", "垃圾费",
    )),
    ("expense", "居住", "宽带网络", "high", (
        "宽带", "光纤", "路由器网费", "网费",
    )),
    ("expense", "居住", "维修家政", "high", (
        "家政", "保洁", "阿姨", "开锁", "通下水道", "家电维修", "搬家", "货拉拉",
    )),

    ("expense", "通讯订阅", "手机话费", "high", (
        "话费", "手机费", "流量包", "中国移动", "中国联通", "中国电信", "广电",
    )),
    ("expense", "通讯订阅", "AI工具", "high", (
        "chatgpt", "openai", "claude", "anthropic", "cursor", "copilot", "midjourney", "gemini", "perplexity", "deepseek",
    )),
    ("expense", "通讯订阅", "会员订阅", "high", (
        "icloud", "apple music", "spotify", "netflix", "youtube premium", "b站大会员", "大会员",
        "爱奇艺", "腾讯视频", "优酷", "芒果tv", "qq音乐", "网易云音乐", "88vip", "京东plus",
        "美团会员", "百度网盘", "夸克网盘", "会员续费", "续费会员",
    )),
    ("expense", "通讯订阅", "云服务软件", "high", (
        "wps", "notion", "1password", "域名", "云服务器", "阿里云", "腾讯云", "aws", "cloudflare", "github", "vpn", "梯子",
    )),

    ("expense", "医疗", "体检牙科", "high", (
        "体检", "美年大健康", "爱康国宾", "牙科", "口腔", "洗牙", "补牙", "拔牙", "配眼镜", "隐形眼镜",
    )),
    ("expense", "医疗", "药品保健", "high", (
        "药店", "药房", "益丰", "老百姓大药房", "大参林", "海王星辰", "买药", "感冒药", "布洛芬", "退烧药", "维生素", "保健品", "鱼油",
    )),
    ("expense", "医疗", "门诊挂号", "high", (
        "医院", "挂号", "门诊", "诊所", "看病", "急诊", "抽血", "拍片", "化验",
    )),
    ("expense", "医疗", "医疗保险", "high", (
        "医保", "百万医疗", "重疾险", "意外险", "保险费", "商业保险",
    )),

    ("expense", "学习", "书籍资料", "high", (
        "多抓鱼", "当当", "微信读书", "kindle", "买书", "书店", "图书", "教材", "专业书", "纸质书", "电子书",
    )),
    ("expense", "学习", "课程培训", "high", (
        "极客时间", "得到", "知乎盐选", "慕课", "coursera", "udemy", "网课", "课程", "培训班", "知识付费", "专栏",
    )),
    ("expense", "学习", "考试报名", "high", (
        "雅思", "托福", "报名费", "考试费", "考证", "驾校", "软考",
    )),
    ("expense", "学习", "文具工具", "high", (
        "文具", "笔记本", "签字笔", "打印", "复印", "晨光",
    )),

    ("expense", "娱乐", "电影演出", "high", (
        "猫眼", "淘票票", "万达影城", "电影票", "看电影", "大麦", "演唱会", "话剧", "音乐会", "脱口秀", "livehouse",
    )),
    ("expense", "娱乐", "游戏充值", "high", (
        "steam", "playstation", "psn", "nintendo", "eshop", "switch游戏", "王者荣耀", "原神", "崩坏", "米哈游", "游戏充值", "氪金", "点券", "游戏月卡",
    )),
    ("expense", "娱乐", "运动健身", "high", (
        "健身房", "私教", "keep", "游泳馆", "羽毛球", "网球", "攀岩", "瑜伽", "台球", "球馆",
    )),
    ("expense", "娱乐", "旅游度假", "high", (
        "酒店", "民宿", "亚朵", "全季", "汉庭", "如家", "希尔顿", "万豪", "迪士尼", "环球影城", "景区门票", "门票", "旅游",
    )),
    ("expense", "娱乐", "休闲玩乐", "high", (
        "剧本杀", "密室", "ktv", "酒吧", "清吧", "足疗", "按摩", "spa", "桌游", "抓娃娃", "盲盒", "泡泡玛特",
    )),

    ("expense", "人情", "红包礼金", "high", (
        "发红包", "随礼", "份子钱", "压岁钱", "礼金",
    )),
    ("expense", "人情", "请客送礼", "high", (
        "送礼", "礼物", "伴手礼", "鲜花", "花店", "请客", "生日礼物",
    )),
    ("expense", "人情", "孝敬长辈", "high", (
        "给爸妈", "给父母", "孝敬", "给家里",
    )),
    ("expense", "人情", "公益捐赠", "high", (
        "捐款", "公益", "腾讯公益", "水滴筹",
    )),

    ("expense", "日用", "快递物流", "high", (
        "顺丰", "中通", "圆通", "韵达", "申通", "极兔", "菜鸟裹裹", "寄快递", "快递费", "邮费",
    )),
    ("expense", "日用", "日化洗护", "high", (
        "洗发水", "沐浴露", "牙膏", "牙刷", "洗衣液", "洗面奶", "卫生纸", "抽纸", "纸巾", "湿巾", "屈臣氏",
    )),
    ("expense", "日用", "商超百货", "high", (
        "山姆", "costco", "开市客", "永辉", "大润发", "沃尔玛", "华润万家", "罗森", "全家", "7-11", "711", "便利店", "名创优品", "miniso", "超市",
    )),
    ("expense", "日用", "居家耗品", "high", (
        "垃圾袋", "电池", "保鲜膜", "衣架", "拖把", "收纳", "日用品", "生活用品",
    )),

    ("expense", "购物", "数码电子", "high", (
        "apple store", "iphone", "ipad", "macbook", "airpods", "耳机", "键盘", "鼠标", "显示器", "充电器", "数据线", "充电宝", "手机壳", "硬盘", "相机", "显卡",
    )),
    ("expense", "购物", "服饰鞋包", "high", (
        "优衣库", "uniqlo", "zara", "h&m", "hm", "ur", "耐克", "nike", "阿迪达斯", "adidas", "lululemon",
        "衣服", "外套", "裤子", "裙子", "鞋子", "运动鞋", "卫衣", "衬衫", "包包", "羽绒服", "袜子",
    )),
    ("expense", "购物", "美妆护肤", "high", (
        "丝芙兰", "兰蔻", "雅诗兰黛", "口红", "防晒", "面霜", "精华", "面膜", "护肤品", "化妆品", "理发", "剪头发", "美甲",
    )),
    ("expense", "购物", "家居家电", "high", (
        "宜家", "ikea", "无印良品", "muji", "床上用品", "台灯", "吹风机", "咖啡机", "电饭煲", "吸尘器", "扫地机", "椅子", "桌子",
    )),
    ("expense", "购物", "运动户外", "high", (
        "迪卡侬", "始祖鸟", "露营", "帐篷", "跑鞋", "泳衣", "球拍",
    )),

    # --- Expense: Low Specificity (General Marketplaces / Super-Apps) ---
    ("expense", "购物", "网购综合", "low", (
        "淘宝", "天猫", "京东", "拼多多", "唯品会", "得物", "抖音商城", "小红书商城", "亚马逊", "网购",
    )),
    ("expense", "餐饮", "正餐堂食", "low", (
        "美团",
    )),

    # --- Income: High Specificity ---
    ("income", "工资", "月薪", "high", ("工资", "月薪", "发薪", "薪资", "底薪")),
    ("income", "工资", "补贴津贴", "high", ("补贴", "津贴", "餐补", "房补", "交通补")),
    ("income", "奖金", "年终奖", "high", ("年终奖", "十三薪", "十四薪")),
    ("income", "奖金", "绩效奖金", "high", ("绩效", "奖金", "项目奖", "提成", "分红奖")),
    ("income", "兼职", "二手闲置", "high", ("闲鱼", "转转", "卖二手", "出闲置", "二手回血")),
    ("income", "兼职", "副业外包", "high", ("兼职", "外包", "私活", "稿费", "咨询费", "副业")),
    ("income", "退款/AA", "朋友AA", "high", ("aa", "转我", "转回", "平摊", "拼单收款")),
    ("income", "退款/AA", "报销入账", "high", ("报销", "差旅报销")),
    ("income", "退款/AA", "退税", "high", ("退税", "个税退税")),
    ("income", "退款/AA", "购物退款", "high", ("退款", "退货", "售后赔付", "价保")),
    ("income", "理财", "利息分红", "high", ("利息", "分红", "股息", "余额宝收益", "理财收益", "定存利息")),
    ("income", "理财", "基金股票收益", "high", ("基金", "股票", "国债", "债基", "etf")),
    ("income", "其他收入", "红包礼金", "high", ("收红包", "红包", "礼金")),
    ("income", "其他收入", "中奖返现", "high", ("返现", "中奖", "立减金")),
)


def _compile_builtin_matcher(norm):
    """Compile ASCII keywords with word boundaries to avoid substring false positives (e.g. 'ur' in 'burger')."""
    if norm.isascii():
        # For 'etc', also avoid matching English abbreviation 'etc.' while still matching '高速ETC' / 'ETC扣费'
        suffix = r"(?![a-z0-9.])" if norm == "etc" else r"(?![a-z0-9])"
        return re.compile(r"(?<![a-z0-9])" + re.escape(norm) + suffix)
    return None


def _build_builtin_index():
    high_entries = []
    low_entries = []
    for kind, cat, sub, spec, keywords in _BUILTIN_RULE_SPECS:
        target = high_entries if spec == "high" else low_entries
        for kw in keywords:
            norm = kw.strip().lower()
            if norm:
                target.append((len(norm), kind, norm, _compile_builtin_matcher(norm), cat, sub, kw))
    # Longest keyword first so specific phrases (e.g. "宠物医院") beat shorter substrings ("医院")
    high_entries.sort(key=lambda x: (-x[0], x[2]))
    low_entries.sort(key=lambda x: (-x[0], x[2]))
    return high_entries, low_entries


_BUILTIN_HIGH, _BUILTIN_LOW = _build_builtin_index()


def canonical_category_names(kind):
    if kind not in DEFAULT_TAXONOMY:
        raise ValueError("kind must be income or expense")
    return [item["category"] for item in DEFAULT_TAXONOMY[kind]]


def taxonomy_summary():
    return {
        "expense": [
            {
                "category": item["category"],
                "subcategories": list(item["subcategories"]),
                "aliases": list(item["aliases"]),
            }
            for item in DEFAULT_TAXONOMY["expense"]
        ],
        "income": [
            {
                "category": item["category"],
                "subcategories": list(item["subcategories"]),
                "aliases": list(item["aliases"]),
            }
            for item in DEFAULT_TAXONOMY["income"]
        ],
        "payment_methods": list(PAYMENT_METHODS),
    }


def normalize_tags(raw_tags):
    """Normalize tags to a clean deduplicated list of strings without leading '#'."""
    if raw_tags is None or raw_tags == "":
        return []
    if isinstance(raw_tags, str):
        tokens = re.split(r"[,，;\s]+", raw_tags.strip())
    elif isinstance(raw_tags, (list, tuple)):
        tokens = []
        for item in raw_tags:
            if not isinstance(item, str):
                raise ValueError("each tag must be a string")
            tokens.append(item)
    else:
        raise ValueError("tags must be an array of strings")
    result = []
    seen = set()
    for raw in tokens:
        cleaned = raw.strip().lstrip("#").strip()
        if not cleaned:
            continue
        if len(cleaned) > MAX_TAG_LEN:
            raise ValueError(f"tag exceeds {MAX_TAG_LEN} characters: {cleaned}")
        key = cleaned.lower()
        if key not in seen:
            seen.add(key)
            result.append(cleaned)
        if len(result) > MAX_TAGS:
            raise ValueError(f"at most {MAX_TAGS} tags are allowed")
    return result


def normalize_payment_method(value):
    """Normalize optional payment method aliases while preserving custom names."""
    if value is None:
        return ""
    if not isinstance(value, str):
        raise ValueError("payment_method must be a string")
    cleaned = value.strip()
    if not cleaned:
        return ""
    if len(cleaned) > 32:
        raise ValueError("payment_method cannot exceed 32 characters")
    return PAYMENT_METHOD_ALIASES.get(cleaned.lower(), cleaned)


def normalize_category(kind, category, subcategory=""):
    """Normalize a category alias to the canonical taxonomy when recognized.

    Returns (canonical_category, resolved_subcategory, was_aliased).
    Unknown custom categories (e.g. '摄影') are preserved cleanly.
    """
    if kind not in ("income", "expense"):
        raise ValueError("kind must be income or expense")
    cat = (category or "").strip()
    sub = (subcategory or "").strip()
    if not cat:
        return "", sub, False
    canon_names = {item["category"].lower(): item["category"] for item in DEFAULT_TAXONOMY[kind]}
    if cat.lower() in canon_names:
        return canon_names[cat.lower()], sub, False
    alias_hit = CATEGORY_ALIASES.get(kind, {}).get(cat.lower())
    if alias_hit is not None:
        mapped_cat, mapped_sub = alias_hit
        return mapped_cat, sub or mapped_sub, True
    return cat, sub, False


def _check_regex_safety(pattern):
    """Reject high-risk catastrophic backtracking (ReDoS) regex constructs."""
    in_class = False
    # Stack entries track whether the current group contains a repeating quantifier or '|' alternation.
    group_has_repeat = [False]
    group_has_alt = [False]
    i = 0
    n = len(pattern)
    last_atom_was_group_with_repeat = False
    last_atom_was_group_with_alt = False
    unbounded_quantifiers = 0
    while i < n:
        ch = pattern[i]
        if ch == "\\":
            if i + 1 < n:
                nxt = pattern[i + 1]
                if not in_class and nxt.isdigit() and nxt != "0":
                    raise ValueError("regex backreferences (e.g. \\1) are not allowed for safety")
                i += 2
            else:
                i += 1
            last_atom_was_group_with_repeat = False
            last_atom_was_group_with_alt = False
            continue
        if in_class:
            if ch == "]":
                in_class = False
            i += 1
            continue
        if ch == "[":
            in_class = True
            last_atom_was_group_with_repeat = False
            last_atom_was_group_with_alt = False
            i += 1
            continue
        if ch == "(":
            if pattern[i : i + 4] == "(?P=":
                raise ValueError("regex backreferences ((?P=...)) are not allowed for safety")
            group_has_repeat.append(False)
            group_has_alt.append(False)
            last_atom_was_group_with_repeat = False
            last_atom_was_group_with_alt = False
            i += 1
            continue
        if ch == ")":
            had_repeat = group_has_repeat.pop() if len(group_has_repeat) > 1 else False
            had_alt = group_has_alt.pop() if len(group_has_alt) > 1 else False
            if had_repeat and group_has_repeat:
                group_has_repeat[-1] = True
            if had_alt and group_has_alt:
                group_has_alt[-1] = True
            last_atom_was_group_with_repeat = had_repeat
            last_atom_was_group_with_alt = had_alt
            i += 1
            continue
        if ch == "|":
            group_has_alt[-1] = True
            last_atom_was_group_with_repeat = False
            last_atom_was_group_with_alt = False
            i += 1
            continue
        if ch in ("+", "*"):
            if last_atom_was_group_with_repeat or last_atom_was_group_with_alt:
                raise ValueError("nested quantifiers or repeated alternations in regex are not allowed for safety")
            unbounded_quantifiers += 1
            if unbounded_quantifiers > MAX_REGEX_UNBOUNDED_QUANTIFIERS:
                raise ValueError("too many unbounded quantifiers in regex for safety")
            group_has_repeat[-1] = True
            last_atom_was_group_with_repeat = False
            last_atom_was_group_with_alt = False
            # Consume optional lazy/possessive modifier
            if i + 1 < n and pattern[i + 1] in ("?", "+"):
                i += 2
            else:
                i += 1
            continue
        if ch == "{":
            m = re.match(r"\{(\d+)(?:,(\d*))?\}", pattern[i:])
            if m:
                min_rep = int(m.group(1))
                max_str = m.group(2)
                is_unbounded = max_str == ""
                is_multi = (max_str is None and min_rep > 1) or is_unbounded or (max_str is not None and max_str != "" and int(max_str) > 1)
                if is_multi:
                    if last_atom_was_group_with_repeat or last_atom_was_group_with_alt:
                        raise ValueError("nested quantifiers or repeated alternations in regex are not allowed for safety")
                    if is_unbounded:
                        unbounded_quantifiers += 1
                        if unbounded_quantifiers > MAX_REGEX_UNBOUNDED_QUANTIFIERS:
                            raise ValueError("too many unbounded quantifiers in regex for safety")
                    group_has_repeat[-1] = True
                last_atom_was_group_with_repeat = False
                last_atom_was_group_with_alt = False
                i += m.end()
                if i < n and pattern[i] in ("?", "+"):
                    i += 1
                continue
        last_atom_was_group_with_repeat = False
        last_atom_was_group_with_alt = False
        i += 1


def validate_regex_pattern(pattern):
    if not isinstance(pattern, str) or not pattern.strip():
        raise ValueError("regex pattern must be a non-empty string")
    if len(pattern) > MAX_REGEX_LEN:
        raise ValueError(f"regex pattern exceeds {MAX_REGEX_LEN} characters")
    _check_regex_safety(pattern)
    try:
        re.compile(pattern, re.IGNORECASE)
    except re.error as exc:
        raise ValueError(f"invalid regex pattern: {exc}") from exc
    return pattern


def compile_user_rule_regex(pattern):
    """Validate and compile a user regex pattern once for repeated matching."""
    try:
        pat = pattern.strip()
        if not pat or len(pat) > MAX_REGEX_LEN:
            return None
        _check_regex_safety(pat)
        return re.compile(pat, re.IGNORECASE)
    except (re.error, ValueError):
        return None


def match_user_rule(rule, *, merchant, text, compiled_rx=None):
    """Return True when a stored user rule matches the transaction merchant/text."""
    mtype = rule["match_type"]
    pat = rule["pattern"].strip()
    pat_low = pat.lower()
    merch_low = (merchant or "").strip().lower()
    text_low = (text or "").strip().lower()
    if mtype == "merchant_exact":
        return bool(merch_low) and merch_low == pat_low
    if mtype == "merchant_contains":
        return bool(merch_low) and pat_low in merch_low
    if mtype == "keyword":
        return pat_low in merch_low or pat_low in text_low
    if mtype == "regex":
        rx = compiled_rx if compiled_rx is not None else compile_user_rule_regex(pat)
        if rx is None:
            return False
        merch_slice = merchant[:MAX_REGEX_INPUT_MERCHANT_LEN] if merchant else ""
        text_slice = text[:MAX_REGEX_INPUT_TEXT_LEN] if text else ""
        return bool((merch_slice and rx.search(merch_slice)) or (text_slice and rx.search(text_slice)))
    return False


def _entry_matches(kw_low, compiled_rx, haystack):
    if compiled_rx is not None:
        return compiled_rx.search(haystack) is not None
    return kw_low in haystack


def _find_builtin_match(entries, kind, merchant_low, text_low):
    # First check explicit merchant match for higher precision, then combined text
    if merchant_low:
        for _, r_kind, kw_low, compiled_rx, cat, sub, raw_kw in entries:
            if r_kind == kind and _entry_matches(kw_low, compiled_rx, merchant_low):
                return cat, sub, raw_kw
    if text_low:
        for _, r_kind, kw_low, compiled_rx, cat, sub, raw_kw in entries:
            if r_kind == kind and _entry_matches(kw_low, compiled_rx, text_low):
                return cat, sub, raw_kw
    return None


def name_matches_plan_item(name, category, merchant, note):
    norm_name = (name or "").strip().lower()
    if not norm_name:
        return False
    fields = [(category or "").strip().lower(), (merchant or "").strip().lower(), (note or "").strip().lower()]
    for val in fields:
        if not val:
            continue
        if norm_name == val:
            return True
        if len(norm_name) >= 2 and norm_name in val:
            return True
        if len(val) >= 2 and val in norm_name:
            return True
    return False


_name_matches_plan_item = name_matches_plan_item


def _match_pending_plan_link(kind, amount_cents, category, merchant, note, pending_fixed, pending_one_offs):
    if kind == "expense":
        for item in pending_fixed:
            if item["amount_cents"] == amount_cents or name_matches_plan_item(
                item["name"], category, merchant, note
            ):
                return f"fixed:{item['id']}", item["name"]
    for ev in pending_one_offs:
        if ev["kind"] == kind and (
            ev["amount_cents"] == amount_cents
            or name_matches_plan_item(ev["name"], category, merchant, note)
        ):
            return f"one_off:{ev['id']}", ev["name"]
    return "", ""


def sort_user_rules(rules):
    """Sort user rules deterministically by priority DESC, match_type specificity, id ASC."""
    type_rank = {"merchant_exact": 0, "merchant_contains": 1, "keyword": 2, "regex": 3}
    return sorted(
        rules,
        key=lambda r: (-int(r.get("priority", 100)), type_rank.get(r["match_type"], 9), r["id"]),
    )


def build_rule_regex_cache(rules):
    """Precompile regex rules once for batch classification or reclassification."""
    cache = {}
    for r in rules:
        if r.get("match_type") == "regex":
            cache[r["id"]] = compile_user_rule_regex(r["pattern"])
    return cache


def classify_transaction(
    item,
    *,
    user_rules=(),
    pending_fixed=(),
    pending_one_offs=(),
    user_rules_sorted=False,
    rule_regex_cache=None,
):
    """Deterministically standardize and classify a transaction candidate.

    Priority order:
    1. User explicit category (category_locked=True) -> 'user_explicit'
    2. User learned/custom rule (category_rules table) -> 'learned_rule'
    3. High-specificity builtin merchant/keyword rule (purpose-first when merchant is generic) -> 'builtin_rule'
    4. AI-suggested specific category (normalized via alias taxonomy) -> 'ai_inferred'
    5. Low-specificity builtin platform rule (e.g. Taobao/JD when AI gave no specific category) -> 'builtin_rule'
    6. Fallback ('其他'/'其他收入' + subcategory='待分类' + needs_review=True) -> 'fallback'
    """
    kind = item.get("kind") or "expense"
    if kind not in ("income", "expense"):
        raise ValueError("kind must be income or expense")

    merchant = (item.get("merchant") or "").strip()
    note = (item.get("note") if item.get("note") is not None else item.get("purpose") or "").strip()
    raw_input = (item.get("raw_input") or "").strip()
    raw_category = (item.get("category") or "").strip()
    raw_subcategory = (item.get("subcategory") or "").strip()
    category_locked = bool(item.get("category_locked", False))
    linked_plan_item = (item.get("linked_plan_item") or "").strip()
    tags = normalize_tags(item.get("tags"))
    payment_method = normalize_payment_method(item.get("payment_method"))
    explicit_review = item.get("needs_review")
    amount_cents = item.get("amount_cents", 0)

    fallback_cat = "其他" if kind == "expense" else "其他收入"
    merchant_low = merchant.lower()
    combined_text = " ".join(part for part in (note, raw_input) if part).strip()
    combined_low = combined_text.lower()

    category = ""
    subcategory = ""
    source = "fallback"
    confidence = 0.30
    matched_rule_id = None
    matched_rule_label = ""
    needs_review = False
    was_aliased = False

    # Priority 1: explicit user lock
    if category_locked and raw_category:
        category, subcategory, was_aliased = normalize_category(kind, raw_category, raw_subcategory)
        source = "user_explicit"
        confidence = 1.0
        matched_rule_label = "用户指定分类"
    else:
        # Priority 2: user self-learned / custom rules
        # Sort stably: priority DESC, then merchant_exact > merchant_contains > keyword > regex, then id ASC
        if user_rules_sorted:
            ordered_rules = [r for r in user_rules if r["kind"] == kind]
        else:
            ordered_rules = sort_user_rules(r for r in user_rules if r["kind"] == kind)
        matched_rule = None
        for rule in ordered_rules:
            compiled = rule_regex_cache.get(rule["id"]) if rule_regex_cache is not None else None
            if match_user_rule(rule, merchant=merchant, text=combined_text, compiled_rx=compiled):
                matched_rule = rule
                break

        if matched_rule is not None:
            rule_cat, rule_sub, was_aliased = normalize_category(
                kind, matched_rule["category"], matched_rule.get("subcategory", "")
            )
            if not rule_sub and raw_subcategory:
                ai_cat_check, _, _ = normalize_category(kind, raw_category, "")
                if ai_cat_check == rule_cat:
                    rule_sub = raw_subcategory
                elif not raw_category:
                    known_subs = next(
                        (item["subcategories"] for item in DEFAULT_TAXONOMY[kind] if item["category"] == rule_cat),
                        (),
                    )
                    if raw_subcategory in known_subs:
                        rule_sub = raw_subcategory
            category, subcategory = rule_cat, rule_sub
            source = "learned_rule"
            confidence = 0.98
            matched_rule_id = matched_rule["id"]
            matched_rule_label = f"规则「{matched_rule['pattern']}」"
            # Merge rule tags without duplicating
            rule_tags = normalize_tags(matched_rule.get("tags", []))
            if rule_tags:
                tags = normalize_tags(tags + rule_tags)
            if not linked_plan_item and matched_rule.get("linked_plan_item"):
                linked_plan_item = matched_rule["linked_plan_item"]
        else:
            # Check AI-provided category first to know whether it is specific (non-fallback)
            ai_cat, ai_sub, ai_aliased = normalize_category(kind, raw_category, raw_subcategory)
            ai_is_specific = bool(ai_cat) and ai_cat != fallback_cat

            # Priority 3: high-specificity builtin rule.
            # Vertical sub-brands (e.g. 美团单车, 京东外卖, 京东PLUS) match _BUILTIN_HIGH directly;
            # only truly generic marketplaces (e.g. 淘宝, 京东, 美团) check note/purpose first.
            merchant_high_hit = _find_builtin_match(_BUILTIN_HIGH, kind, merchant_low, "") if merchant_low else None
            is_generic_merchant = (
                bool(merchant_low)
                and merchant_high_hit is None
                and _find_builtin_match(_BUILTIN_LOW, kind, merchant_low, "") is not None
            )
            if merchant_high_hit is not None:
                high_hit = merchant_high_hit
            elif is_generic_merchant:
                high_hit = _find_builtin_match(_BUILTIN_HIGH, kind, "", combined_low)
            else:
                high_hit = _find_builtin_match(_BUILTIN_HIGH, kind, merchant_low, combined_low)

            if high_hit is not None:
                b_cat, b_sub, b_kw = high_hit
                if ai_is_specific and ai_cat == b_cat and ai_sub:
                    # Keep AI's more specific subcategory when primary category agrees
                    category, subcategory = b_cat, ai_sub
                else:
                    category, subcategory = b_cat, b_sub
                source = "builtin_rule"
                confidence = 0.90
                matched_rule_label = f"内置词库「{b_kw}」"
            elif ai_is_specific:
                # Priority 4: AI semantic inference normalized through canonical taxonomy
                category, subcategory, was_aliased = ai_cat, ai_sub, ai_aliased
                source = "ai_inferred"
                confidence = 0.80
                matched_rule_label = "AI语义归类"
            else:
                # Priority 5: low-specificity generic platform rule (e.g. CLI direct input with merchant="淘宝")
                low_hit = _find_builtin_match(_BUILTIN_LOW, kind, merchant_low, combined_low)
                if low_hit is not None:
                    b_cat, b_sub, b_kw = low_hit
                    category, subcategory = b_cat, b_sub
                    source = "builtin_rule"
                    confidence = 0.72
                    matched_rule_label = f"平台默认「{b_kw}」"
                else:
                    # Priority 6: safe fallback with review flag
                    category = fallback_cat
                    subcategory = raw_subcategory or "待分类"
                    source = "fallback"
                    confidence = 0.30
                    needs_review = True
                    matched_rule_label = "低置信度待复核"

    if explicit_review is not None:
        needs_review = bool(explicit_review)

    suggested_link = ""
    suggested_link_name = ""
    if not linked_plan_item:
        suggested_link, suggested_link_name = _match_pending_plan_link(
            kind, amount_cents, category, merchant, note, pending_fixed, pending_one_offs
        )

    return {
        "category": category,
        "subcategory": subcategory,
        "merchant": merchant,
        "tags": tags,
        "payment_method": payment_method,
        "linked_plan_item": linked_plan_item,
        "category_source": source,
        "confidence": confidence,
        "needs_review": needs_review,
        "was_aliased": was_aliased,
        "matched_rule_id": matched_rule_id,
        "matched_rule_label": matched_rule_label,
        "suggested_link": suggested_link,
        "suggested_link_name": suggested_link_name,
    }
