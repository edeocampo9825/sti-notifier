# STI eLMS Assignment Notifier — UI Update

## Included Files
- `index.html`: Redesigned Light & Dark Mode interface with 4 summary cards, search & course filter drawer, compact task cards, and a 4-tab bottom navigation bar (`Home`, `My Courses`, `Calendar`, `Settings`).
- `manifest.json`: Updated PWA manifest with warm cream background/theme color.
- `sw.js`: Updated Service Worker (`sti-elms-notifier-v2`) with network-first caching so mobile browsers load the new UI immediately.
- `requirements.txt`: Preserved from your repository.

## How to Deploy to GitHub Pages
1. Extract this ZIP file on your laptop.
2. Open your `sti-notifier` repository on GitHub (`edeocampo9825/sti-notifier`).
3. Click **Add file > Upload files**, drag `index.html`, `manifest.json`, and `sw.js` into the upload area, and click **Commit changes**.
4. Wait ~30 seconds for GitHub Pages to rebuild, then reload `https://edeocampo9825.github.io/sti-notifier/`.
