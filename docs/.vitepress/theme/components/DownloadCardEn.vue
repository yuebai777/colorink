<template>
  <div class="ck-download-content">
    <!-- Primary Download Card -->
    <div class="ck-dl-box">
      <!-- Main Download Action (Windows Installer) -->
      <div class="ck-dl-primary-action">
        <a
          class="ck-dl-btn-huge"
          href="https://github.com/yuebai777/colorink/releases/latest/download/Colorink-Setup.exe"
          download
        >
          <span class="ck-btn-icon">🚀</span>
          <span>
            Download Colorink Installer (Recommended)
            <span class="ck-dl-btn-meta">Instant launch · Per-user or all-users setup · Seamless in-app updates (.exe)</span>
          </span>
        </a>
      </div>

      <!-- Secondary note for Portable packages -->
      <div class="ck-dl-subnote">
        💡 Prefer a portable build? Download
        <a
          href="https://github.com/yuebai777/colorink/releases/latest/download/Colorink.exe"
          download
        >
          Standalone Onefile (Colorink.exe)
        </a>
        or
        <a
          href="https://github.com/yuebai777/colorink/releases/latest/download/Colorink-Onedir.zip"
          download
        >
          Directory Archive (Colorink-Onedir.zip)
        </a>
        .
      </div>

      <!-- Mirror Bar -->
      <div class="ck-mirror-bar">
        <span class="ck-mirror-tag">⚡ Fast Mirror</span>
        <span>If direct GitHub download is slow in your region:</span>
        <a
          class="ck-mirror-link"
          href="https://ghfast.top/https://github.com/yuebai777/colorink/releases/latest/download/Colorink-Setup.exe"
          download
        >
          Installer Mirror
        </a>
        <span>·</span>
        <a
          class="ck-mirror-link"
          href="https://ghfast.top/https://github.com/yuebai777/colorink/releases/latest/download/Colorink.exe"
          download
        >
          Standalone Mirror
        </a>
        <span>·</span>
        <a
          class="ck-mirror-link"
          href="https://ghfast.top/https://github.com/yuebai777/colorink/releases/latest/download/Colorink-Onedir.zip"
          download
        >
          Onedir Mirror
        </a>
      </div>
    </div>

    <!-- Security Note -->
    <div class="ck-dl-notice">
      <strong>🛡️ First Launch Note:</strong><br />
      Colorink is a 100% free open-source project. If Windows SmartScreen displays "Windows protected your PC", click <strong>"More info"</strong> → <strong>"Run anyway"</strong> to launch. The complete source code is available on GitHub.
    </div>
  </div>
</template>

<script setup>
</script>
