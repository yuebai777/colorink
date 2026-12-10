<template>
  <div class="ck-download-content">
    <!-- 核心下载主卡片 -->
    <div class="ck-dl-box">
      <!-- 主下载按钮（Windows 安装程序） -->
      <div class="ck-dl-primary-action">
        <a
          class="ck-dl-btn-huge"
          href="https://github.com/yuebai777/colorink/releases/latest/download/Colorink-Setup.exe"
          download
        >
          <span class="ck-btn-icon">🚀</span>
          <span>
            立即下载 Colorink 安装版（推荐）
            <span class="ck-dl-btn-meta">秒启 · 可选当前用户免管理员安装 · 支持应用内自动更新 (.exe)</span>
          </span>
        </a>
      </div>

      <!-- 辅助小字（引导下载绿色版） -->
      <div class="ck-dl-subnote">
        💡 需要免安装绿色版？也可下载
        <a
          href="https://github.com/yuebai777/colorink/releases/latest/download/Colorink.exe"
          download
        >
          单文件独立版 (Colorink.exe)
        </a>
        或
        <a
          href="https://github.com/yuebai777/colorink/releases/latest/download/Colorink-Onedir.zip"
          download
        >
          解压目录版 (Colorink-Onedir.zip)
        </a>
        。
      </div>

      <!-- 国内高速下载加速通道 -->
      <div class="ck-mirror-bar">
        <span class="ck-mirror-tag">⚡ 国内加速</span>
        <span>如遇 GitHub 直连下载缓慢，请点击高速镜像：</span>
        <a
          class="ck-mirror-link"
          href="https://ghfast.top/https://github.com/yuebai777/colorink/releases/latest/download/Colorink-Setup.exe"
          download
        >
          安装版镜像
        </a>
        <span>·</span>
        <a
          class="ck-mirror-link"
          href="https://ghfast.top/https://github.com/yuebai777/colorink/releases/latest/download/Colorink.exe"
          download
        >
          独立版镜像
        </a>
        <span>·</span>
        <a
          class="ck-mirror-link"
          href="https://ghfast.top/https://github.com/yuebai777/colorink/releases/latest/download/Colorink-Onedir.zip"
          download
        >
          解压版镜像
        </a>
      </div>
    </div>

    <!-- 初次启动安全提示 -->
    <div class="ck-dl-notice">
      <strong>🛡️ 初次启动提示：</strong><br />
      Colorink 为个人全免费开源软件，尚未采购微软企业代码签名证书。若初次运行提示「Windows 已保护你的电脑」或「未知发行者」：<br />
      请点击界面上的 <strong>「更多信息」</strong> → <strong>「仍要运行」</strong> 即可正常开启。代码完全开源透明，请放心使用。
    </div>
  </div>
</template>

<script setup>
</script>
