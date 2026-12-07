import { defineConfig } from 'vitepress'
import mathjax3 from 'markdown-it-mathjax3'
import { getSidebar } from './sidebar.mjs'

const configuredBase = process.env.BASE_PATH || '/'
const base = /^[A-Za-z]:[\\/]/.test(configuredBase) ? '/' : configuredBase
const normalizedBase =
  base === '/' ? '/' : `/${base.replace(/^\/+|\/+$/g, '')}/`

export default defineConfig({
  lang: 'zh-CN',
  title: 'AI Learning Blog',
  description: '面向人工智能、大模型与智能体求职的学习笔记',
  base: normalizedBase,
  srcDir: 'docs',
  lastUpdated: true,
  // 写作素材与不公开内容不参与构建：
  // - XiaoAI/**（git-crypt 加密，不开源）与紧邻的 XiaoAIClaw 学习教程
  // - agent/appendix/rsi/rsi.md（本地素材，.gitignore 已排除）
  // - interview/appendix/**（求职计划与 JD 原文等私人材料）
  // - rf/appendix/verl/**（实验代码工作区，不是网页内容）
  srcExclude: [
    'projects/appendix/XiaoAI/**',
    'projects/appendix/README.md',
    'agent/appendix/rsi/rsi.md',
    'interview/appendix/**',
    'rf/appendix/verl/**'
  ],
  ignoreDeadLinks: [
    /\.cpp$/,
    /\.cxx$/,
    /\.cc$/,
    /\.c$/,
    /\.h$/,
    /\.hpp$/,
    /\.hxx$/,
    // PPT/幻灯片导出与实验笔记本放在 public/ 下，作为下载文件而非页面
    /\/slides\//,
    /\.ipynb$/
  ],

  themeConfig: {
    siteTitle: 'AI Learning Blog',
    nav: [
      { text: '学习路线', link: '/roadmap' },
      { text: '大模型', link: '/llm/' },
      { text: 'RAG', link: '/rag/' },
      { text: '智能体', link: '/agent/' },
      { text: '强化学习', link: '/rf/' },
      { text: 'AI Infra', link: '/ai-infra/' },
      { text: '项目实践', link: '/projects/' },
      { text: '论文阅读', link: '/paper-reading/' },
      { text: '面试准备', link: '/interview/' },
      { text: 'GitHub', link: 'https://github.com/fish-wc/ai-learning-blog' }
    ],

    sidebar: getSidebar(),
    outline: {
      level: [2, 3],
      label: '本页目录'
    },
    search: {
      provider: 'local'
    },
    socialLinks: [
      { icon: 'github', link: 'https://github.com/fish-wc/ai-learning-blog' }
    ],
    editLink: {
      pattern: 'https://github.com/fish-wc/ai-learning-blog/edit/main/docs/:path',
      text: '在 GitHub 上编辑此页'
    },
    docFooter: {
      prev: '上一页',
      next: '下一页'
    },
    lastUpdated: {
      text: '最后更新于'
    },
    footer: {
      message: '持续学习，持续输出。',
      copyright: 'Copyright © 2026 AI Learning Blog'
    }
  },

  markdown: {
    lineNumbers: true,
    config: (md) => {
      md.use(mathjax3)
    }
  }
})
