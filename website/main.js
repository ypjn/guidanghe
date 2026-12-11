(() => {
  document.querySelectorAll(".copy-hash").forEach((button) => {
    const status = button.parentElement?.querySelector(".copy-status");
    button.addEventListener("click", async () => {
      const value = button.dataset.copy || "";
      const code = button.parentElement?.querySelector("code");
      let copied = false;
      try {
        await navigator.clipboard.writeText(value);
        copied = true;
      } catch {
        if (code) {
          const range = document.createRange();
          range.selectNodeContents(code);
          const selection = window.getSelection();
          selection?.removeAllRanges();
          selection?.addRange(range);
        }
      }
      if (status) status.textContent = copied ? "已复制" : "请手动复制";
      window.setTimeout(() => {
        if (status) status.textContent = "";
      }, 2000);
    });
  });

  if (window.matchMedia("(prefers-reduced-motion: reduce)").matches) return;

  const visual = document.querySelector(".hero-visual");
  const boxes = document.querySelector(".boxes");
  if (!visual || !boxes) return;

  visual.addEventListener("pointermove", (event) => {
    const rect = visual.getBoundingClientRect();
    const x = (event.clientX - rect.left) / rect.width - 0.5;
    const y = (event.clientY - rect.top) / rect.height - 0.5;
    boxes.style.transform = `perspective(900px) rotateY(${x * 8}deg) rotateX(${-y * 5}deg)`;
  });

  visual.addEventListener("pointerleave", () => {
    boxes.style.transform = "";
  });
})();
