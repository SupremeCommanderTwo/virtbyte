const copy = document.querySelector("[data-copy]");
const status = document.getElementById("copy-status");

if (copy && status && navigator.clipboard) {
  const commands = document.getElementById(copy.dataset.copy);
  if (commands) {
    copy.hidden = false;
    copy.addEventListener("click", async () => {
      try {
        await navigator.clipboard.writeText(commands.textContent.trim());
        copy.textContent = "Copied";
        status.textContent = "Quick-start commands copied.";
      } catch {
        status.textContent = "Copy failed. Select and copy the commands manually.";
        copy.textContent = "Retry copy";
      }
    });
  }
}
