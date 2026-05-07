import { App, Modal, normalizePath, Notice, Setting } from "obsidian";

import { applyFileAction } from "./file-ops";
import { AgentFileAction } from "./types";
import { randomId } from "./utils";

interface ProjectInitConfig {
  projectName: string;
}

interface ProjectInitBuildConfig {
  projectName: string;
  rootDir: string;
}

interface ProjectInitTemplate {
  path: string;
  nfType: string;
  title: string;
  body: string;
  extraFrontmatter?: Record<string, string | string[]>;
}

interface ProjectInitResult {
  applied: number;
  skipped: string[];
  failed: number;
  failures: string[];
}

export interface ProjectInitPlan {
  rootDir: string;
  projectName: string;
  actions: AgentFileAction[];
  skipped: string[];
}

export interface ProjectInitializationSummary extends ProjectInitPlan {
  applied: number;
  failed: number;
  failures: string[];
}

const DEFAULT_PROJECT_ROOT = "";
const DEFAULT_PROJECT_NAME = "未命名作品";
const VAULT_ROOT_LABEL = "Vault 根目录";

export async function prepareProjectInitialization(app: App): Promise<ProjectInitPlan | null> {
  const config = await requestProjectInitConfig(app);
  if (!config) {
    return null;
  }

  const rootDir = DEFAULT_PROJECT_ROOT;
  const projectName = config.projectName.trim() || DEFAULT_PROJECT_NAME;
  const actions = buildProjectInitActions(app, { projectName, rootDir });
  return {
    rootDir,
    projectName,
    actions: actions.actions,
    skipped: actions.skipped,
  };
}

export async function runProjectInitialization(app: App): Promise<ProjectInitializationSummary | null> {
  const plan = await prepareProjectInitialization(app);
  if (!plan) {
    return null;
  }

  if (plan.actions.length === 0) {
    new Notice(`NovelForge: 设定骨架已存在，跳过 ${plan.skipped.length} 项。`);
    return {
      ...plan,
      applied: 0,
      failed: 0,
      failures: [],
    };
  }

  const result = await applyProjectInitActions(app, plan.actions);
  const skipped = [...plan.skipped, ...result.skipped];
  const details = [
    `创建 ${result.applied} 项`,
    skipped.length > 0 ? `跳过 ${skipped.length} 项` : "",
    result.failed > 0 ? `失败 ${result.failed} 项` : "",
  ].filter(Boolean);
  new Notice(`NovelForge 初始化完成：${details.join("，")}。`);
  return {
    ...plan,
    skipped,
    applied: result.applied,
    failed: result.failed,
    failures: result.failures,
  };
}

export function buildProjectInitActions(
  app: App,
  config: ProjectInitBuildConfig
): { actions: AgentFileAction[]; skipped: string[] } {
  const rootDir = safeProjectRoot(config.rootDir);
  const projectName = config.projectName.trim() || DEFAULT_PROJECT_NAME;
  const folders = [
    "00_作品",
    "01_世界观",
    "02_大纲",
    "02_大纲/卷纲",
    "02_大纲/情节线",
    "03_人物",
    "03_人物/角色卡",
    "04_章节规划",
    "04_章节规划/第01卷",
    "正文",
    "正文/第01卷",
    "06_提案与变更",
  ];
  const skipped: string[] = [];
  const actions: AgentFileAction[] = [];

  for (const folder of folders) {
    const targetPath = joinVaultPath(rootDir, folder);
    if (pathExists(app, targetPath)) {
      skipped.push(targetPath);
      continue;
    }
    actions.push(createFolderAction(targetPath));
  }

  for (const template of projectTemplates()) {
    const targetPath = joinVaultPath(rootDir, template.path);
    if (pathExists(app, targetPath)) {
      skipped.push(targetPath);
      continue;
    }
    actions.push(createFileAction(targetPath, template, projectName, rootDir));
  }

  return { actions, skipped };
}

async function applyProjectInitActions(
  app: App,
  actions: AgentFileAction[]
): Promise<ProjectInitResult> {
  let applied = 0;
  let failed = 0;
  const skipped: string[] = [];
  const failures: string[] = [];

  for (const action of actions) {
    if (pathExists(app, action.target_path)) {
      skipped.push(action.target_path);
      continue;
    }

    const result = await applyFileAction(app, action);
    if (result.ok) {
      applied += 1;
    } else {
      failed += 1;
      failures.push(`${action.target_path}: ${result.message}`);
      new Notice(`NovelForge 初始化失败：${result.message}`);
    }
  }

  return { applied, skipped, failed, failures };
}

function requestProjectInitConfig(app: App): Promise<ProjectInitConfig | null> {
  return new Promise((resolve) => {
    new ProjectInitModal(app, resolve).open();
  });
}

class ProjectInitModal extends Modal {
  private projectName = "";
  private resolved = false;

  constructor(
    app: App,
    private readonly onSubmit: (config: ProjectInitConfig | null) => void
  ) {
    super(app);
    this.titleEl.setText("Initialize Novel Settings");
  }

  onOpen() {
    const { contentEl } = this;
    contentEl.empty();
    contentEl.createEl("p", {
      text: `在当前 Obsidian vault 根目录创建小说设定骨架；已有文件会跳过，不会覆盖。`,
    });

    new Setting(contentEl)
      .setName("作品名称")
      .setDesc("用于设定主页标题和 frontmatter 的 project 字段。可留空。")
      .addText((text) => {
        text
          .setPlaceholder("例如：诡道长生")
          .setValue(this.projectName)
          .onChange((value) => {
            this.projectName = value;
          });
      });

    new Setting(contentEl)
      .addButton((button) =>
        button
          .setButtonText("Cancel")
          .onClick(() => {
            this.resolve(null);
          })
      )
      .addButton((button) =>
        button
          .setCta()
          .setButtonText("Initialize")
          .onClick(() => {
            this.resolve({
              projectName: this.projectName.trim(),
            });
          })
      );
  }

  onClose() {
    if (!this.resolved) {
      this.onSubmit(null);
    }
  }

  private resolve(config: ProjectInitConfig | null) {
    this.resolved = true;
    this.onSubmit(config);
    this.close();
  }
}

function createFolderAction(targetPath: string): AgentFileAction {
  return {
    action_id: randomId(),
    type: "create_folder",
    target_path: targetPath,
    summary: `创建设定目录：${targetPath}`,
    risk: "low",
  };
}

function createFileAction(
  targetPath: string,
  template: ProjectInitTemplate,
  projectName: string,
  rootDir: string
): AgentFileAction {
  return {
    action_id: randomId(),
    type: "create_file",
    target_path: targetPath,
    summary: `创建规划模板：${template.title}`,
    risk: "low",
    content: renderTemplate(template, projectName, rootDir),
  };
}

function renderTemplate(template: ProjectInitTemplate, projectName: string, rootDir: string): string {
  const frontmatter: Record<string, string | string[]> = {
    nf_type: template.nfType,
    project: projectName,
    status: "draft",
    ...(template.extraFrontmatter ?? {}),
  };
  const yaml = Object.entries(frontmatter)
    .map(([key, value]) => renderYamlValue(key, value))
    .join("\n");
  return `---\n${yaml}\n---\n\n# ${template.title}\n\n${template.body.trim()}\n`;
}

function renderYamlValue(key: string, value: string | string[]): string {
  if (Array.isArray(value)) {
    if (value.length === 0) {
      return `${key}: []`;
    }
    return `${key}:\n${value.map((item) => `  - ${quoteYaml(item)}`).join("\n")}`;
  }
  return `${key}: ${quoteYaml(value)}`;
}

function quoteYaml(value: string): string {
  return JSON.stringify(value);
}

function projectTemplates(): ProjectInitTemplate[] {
  return [
    {
      path: "作品设定主页.md",
      nfType: "project",
      title: "作品设定主页",
      body: `
## 作品一句话

- 这本书最想给读者的核心爽感是什么？
- 主角的长期目标是什么？
- 读者为什么愿意追到百万字？

## 当前优先补全

- [ ] 世界观硬规则
- [ ] 系列大纲
- [ ] 第 1 卷卷纲
- [ ] 主角人物弧光
- [ ] 前 10 章章节目标
`,
    },
    {
      path: "00_作品/创作说明.md",
      nfType: "project_note",
      title: "创作说明",
      body: `
## 写作定位

- 类型、题材和主要读者是谁？
- 节奏偏快、偏慢，还是阶段性爆发？
- 文风有什么必须保持的特征？

## 禁区

- 哪些设定或桥段不希望 Agent 自动引入？
- 哪些内容必须先向作者确认？
`,
    },
    {
      path: "01_世界观/世界观总览.md",
      nfType: "world",
      title: "世界观总览",
      body: `
## 核心冲突

- 这个世界最核心的冲突是什么？
- 普通人、强者、统治者分别受什么规则约束？
- 哪些规则绝不能被随意打破？

## 已确认硬规则

- 
`,
    },
    {
      path: "01_世界观/力量体系.md",
      nfType: "world",
      title: "力量体系",
      body: `
## 境界或能力层级

- 能力从低到高如何分层？
- 每一层的代价、限制和标志是什么？
- 升级需要资源、悟性、血脉、仪式，还是其他条件？

## 禁忌与反噬

- 哪些能力会带来不可逆后果？
- 哪些力量不能被主角随意获得？
`,
    },
    {
      path: "01_世界观/势力与地图.md",
      nfType: "world",
      title: "势力与地图",
      body: `
## 主要势力

- 哪些势力掌握资源？
- 哪些势力与主角天然敌对？
- 哪些势力适合成为阶段性盟友？

## 地图层级

- 新手村、区域、王朝、宗门、禁地或上界如何排列？
- 主角每一阶段离开旧地图的理由是什么？
`,
    },
    {
      path: "02_大纲/系列大纲.md",
      nfType: "series_outline",
      title: "系列大纲",
      body: `
## 全书主线

- 主角最终要抵达哪里？
- 全书最大的秘密是什么？
- 终局时主角会失去什么、得到什么？

## 阶段目标

- 前 30 万字完成什么阶段目标？
- 前 60 万字完成什么阶段目标？
- 前 100 万字完成什么阶段目标？
`,
    },
    {
      path: "02_大纲/卷纲/第01卷.md",
      nfType: "volume_outline",
      title: "第01卷",
      extraFrontmatter: {
        volume: "第01卷",
        parents: ["02_大纲/系列大纲.md"],
      },
      body: `
## 本卷目标

- 本卷主角要解决什么外部问题？
- 本卷主角要完成什么内部变化？
- 本卷高潮和反转是什么？

## 爽点与钩子

- 每 3 到 5 章应出现哪些推进？
- 本卷结尾留下什么悬念？
`,
    },
    {
      path: "02_大纲/情节线/主线.md",
      nfType: "plotline",
      title: "主线",
      extraFrontmatter: {
        parents: ["02_大纲/系列大纲.md"],
      },
      body: `
## 主线问题

- 主角追逐的核心答案是什么？
- 反派或阻力如何逐步升级？
- 哪些伏笔需要提前埋下？

## 阶段回收

- 第 1 卷需要回收哪些小伏笔？
- 哪些秘密必须延后揭开？
`,
    },
    {
      path: "03_人物/主要人物弧光.md",
      nfType: "character_arc",
      title: "主要人物弧光",
      body: `
## 主角

- 角色最强烈的欲望是什么？
- 角色一开始相信的错误观念是什么？
- 哪些事件会改变他？

## 关键配角

- 他们各自代表什么价值观或诱惑？
- 他们与主角的关系会如何变化？
`,
    },
    {
      path: "03_人物/角色卡/主角.md",
      nfType: "character",
      title: "主角",
      body: `
## 基础信息

- 姓名：
- 初始身份：
- 外在目标：
- 内在缺口：

## 能力与限制

- 初始能力是什么？
- 最大短板是什么？
- 不能轻易突破的限制是什么？
`,
    },
    {
      path: "04_章节规划/第01卷/章节目标索引.md",
      nfType: "chapter_goal_index",
      title: "章节目标索引",
      extraFrontmatter: {
        volume: "第01卷",
        parents: ["02_大纲/卷纲/第01卷.md"],
      },
      body: `
## 使用方式

- 这里先记录第 1 卷章节目标索引，不需要一次性写完所有章节。
- 每章目标可以之后拆成独立文件、场景列表和 beat。

## 前 10 章草案

| 章节 | 目标 | 信息增量 | 爽点/悬念 | 状态 |
| --- | --- | --- | --- | --- |
| 第001章 |  |  |  | draft |
`,
    },
    {
      path: "06_提案与变更/待确认.md",
      nfType: "proposal_index",
      title: "待确认",
      body: `
## 待确认变更

- Agent 发现的新实体、新事实、新关系或高风险规划变更，可以先记录在这里。
- 这里不是正式事实库，作者确认后再写入对应设定或规划文件。
`,
    },
  ];
}

function pathExists(app: App, path: string): boolean {
  return Boolean(app.vault.getAbstractFileByPath(path));
}

function joinVaultPath(root: string, child: string): string {
  return normalizePath([root, child].filter(Boolean).join("/"));
}

function safeProjectRoot(input: string): string {
  const cleaned = normalizePath((input.trim() || DEFAULT_PROJECT_ROOT).replace(/^\/+/, ""));
  const parts = cleaned
    .split("/")
    .map((part) => sanitizePathPart(part))
    .filter(Boolean);
  return parts.join("/");
}

export function getProjectRootLabel(rootDir: string): string {
  return rootDir || VAULT_ROOT_LABEL;
}

function sanitizePathPart(value: string): string {
  return value
    .replace(/[\\/:*?"<>|#[\]^]/g, " ")
    .replace(/\s+/g, " ")
    .trim()
    .replace(/^\.+/, "")
    .slice(0, 80);
}
