// Caryanams mini-website: shared behaviour for every page.
// Each init function checks for its own elements, so this file can be
// included on every page (inventory, about, etc.) without errors.

function initMobileNav() {
  const nav = document.getElementById("main-nav");
  const toggle = document.querySelector(".nav-toggle");
  if (!nav || !toggle) return;

  const icon = toggle.querySelector("i");

  function setOpen(isOpen) {
    nav.classList.toggle("is-open", isOpen);
    toggle.setAttribute("aria-expanded", String(isOpen));
    toggle.setAttribute("aria-label", isOpen ? "Close menu" : "Open menu");
    icon.className = isOpen ? "fa-solid fa-xmark" : "fa-solid fa-bars";
  }

  toggle.addEventListener("click", () => {
    setOpen(!nav.classList.contains("is-open"));
  });

  nav.addEventListener("click", (event) => {
    if (event.target.closest("a")) setOpen(false);
  });

  document.addEventListener("keydown", (event) => {
    if (event.key === "Escape") setOpen(false);
  });
}

function initHeaderShadow() {
  const header = document.querySelector(".site-header");
  if (!header) return;

  const update = () => header.classList.toggle("is-scrolled", window.scrollY > 8);
  update();
  window.addEventListener("scroll", update, { passive: true });
}

function initFuelFilter() {
  const tabs = document.querySelectorAll(".filter-tab");
  const cards = document.querySelectorAll(".car-card");
  const emptyState = document.getElementById("empty-state");
  if (tabs.length === 0) return;

  function applyFilter(fuel) {
    let visibleCount = 0;

    for (const card of cards) {
      const matches = fuel === "all" || card.dataset.fuel === fuel;
      card.hidden = !matches;
      if (matches) visibleCount += 1;
    }

    for (const tab of tabs) {
      const isActive = tab.dataset.filter === fuel;
      tab.classList.toggle("is-active", isActive);
      tab.setAttribute("aria-pressed", String(isActive));
    }

    if (emptyState) emptyState.hidden = visibleCount > 0;
  }

  for (const tab of tabs) {
    tab.addEventListener("click", () => applyFilter(tab.dataset.filter));
  }
}

// A missing car photo falls back to the gradient + car icon behind it.
function initImageFallbacks() {
  for (const img of document.querySelectorAll(".car-media img")) {
    const showPlaceholder = () => img.remove();

    // The error event may have fired before this script ran
    if (img.complete && img.naturalWidth === 0) {
      showPlaceholder();
    } else {
      img.addEventListener("error", showPlaceholder, { once: true });
    }
  }
}

// Signed-in visitor menu in the header.
function initUserMenu() {
  const menu = document.querySelector(".ms-user-menu");
  if (!menu) return;

  const button = menu.querySelector("button");
  const dropdown = menu.querySelector(".ms-dropdown");

  function setOpen(isOpen) {
    dropdown.hidden = !isOpen;
    button.setAttribute("aria-expanded", String(isOpen));
  }

  button.addEventListener("click", () => setOpen(dropdown.hidden));
  document.addEventListener("click", (event) => {
    if (!menu.contains(event.target)) setOpen(false);
  });
  document.addEventListener("keydown", (event) => {
    if (event.key === "Escape") setOpen(false);
  });
}

initMobileNav();
initHeaderShadow();
initFuelFilter();
initImageFallbacks();
initUserMenu();
