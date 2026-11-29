(() => {
  const form = document.getElementById("apple-appearance-form");
  const data = JSON.parse(document.getElementById("apple-preview-data").textContent);
  const field = id => document.getElementById(id);
  const text = id => field(id).value;
  const logo = field("preview-logo");
  const icon = field("preview-icon");
  const strip = field("preview-strip");
  const imageUrls = {logo: data.logo_url, strip: data.strip_url, icon: data.icon_url};
  const temporaryUrls = {};
  const backFields = field("back-fields");
  let nextBackId = Date.now();
  let backDrag = null;

  function announceBackPosition(item) {
    const position = Array.from(backFields.children).indexOf(item) + 1;
    field("back-order-announcement").textContent =
      `${item.querySelector("summary").textContent.trim()} : position ${position} sur ${backFields.children.length}.`;
  }

  function updateDropTarget() {
    const items = Array.from(backFields.children).filter(item => item !== backDrag.item);
    backFields.querySelectorAll(".back-drop-before, .back-drop-after").forEach(item => {
      item.classList.remove("back-drop-before", "back-drop-after");
    });
    backDrag.target = items.find(item => {
      const rect = item.getBoundingClientRect();
      return backDrag.y < rect.top + rect.height / 2;
    }) || null;
    if (backDrag.target) backDrag.target.classList.add("back-drop-before");
    else if (items.length) items[items.length - 1].classList.add("back-drop-after");
  }

  function scrollWhileDragging() {
    if (!backDrag) return;
    backDrag.frame = null;
    const direction = backDrag.y < 48 ? -1 : backDrag.y > window.innerHeight - 48 ? 1 : 0;
    if (!direction) return;
    const previousY = window.scrollY;
    window.scrollBy(0, direction * 12);
    updateDropTarget();
    if (window.scrollY !== previousY) backDrag.frame = requestAnimationFrame(scrollWhileDragging);
  }

  function finishBackDrag(cancelled) {
    if (!backDrag) return;
    const {item, target, frame, moved} = backDrag;
    backDrag = null;
    if (frame !== null) cancelAnimationFrame(frame);
    item.classList.remove("back-dragging");
    backFields.querySelectorAll(".back-drop-before, .back-drop-after").forEach(element => {
      element.classList.remove("back-drop-before", "back-drop-after");
    });
    if (!cancelled && moved) {
      backFields.insertBefore(item, target);
      updatePreview();
      announceBackPosition(item);
    }
  }

  backFields.addEventListener("pointerdown", event => {
    const handle = event.target.closest("[data-back-drag]");
    if (!handle || backDrag || event.button !== 0 || !event.isPrimary) return;
    const item = handle.closest("[data-back-slot]");
    backDrag = {item, pointerId: event.pointerId, y: event.clientY, target: null, frame: null, moved: false};
    handle.setPointerCapture(event.pointerId);
    handle.focus();
    item.classList.add("back-dragging");
    event.preventDefault();
  });
  backFields.addEventListener("pointermove", event => {
    if (!backDrag || event.pointerId !== backDrag.pointerId) return;
    backDrag.y = event.clientY;
    backDrag.moved = true;
    updateDropTarget();
    if (backDrag.frame === null) backDrag.frame = requestAnimationFrame(scrollWhileDragging);
  });
  backFields.addEventListener("pointerup", event => {
    if (backDrag && event.pointerId === backDrag.pointerId) finishBackDrag(false);
  });
  for (const eventName of ["pointercancel", "lostpointercapture"]) {
    backFields.addEventListener(eventName, event => {
      if (backDrag && event.pointerId === backDrag.pointerId) finishBackDrag(true);
    });
  }
  backFields.addEventListener("keydown", event => {
    const handle = event.target.closest("[data-back-drag]");
    if (!handle || backDrag || !["ArrowUp", "ArrowDown"].includes(event.key)) return;
    const item = handle.closest("[data-back-slot]");
    const sibling = event.key === "ArrowUp" ? item.previousElementSibling : item.nextElementSibling;
    if (sibling) {
      if (event.key === "ArrowUp") backFields.insertBefore(item, sibling);
      else backFields.insertBefore(sibling, item);
      handle.focus();
      updatePreview();
      announceBackPosition(item);
    }
    event.preventDefault();
  });

  function syncFieldControls(controls) {
    const choice = controls.querySelector("[data-source-choice]").value;
    controls.querySelector("[data-source-value]").value = choice === "customer_name"
      ? controls.querySelector("[data-name-mode]").value : choice;
    controls.querySelector("[data-name-panel]").hidden = choice !== "customer_name";
    controls.querySelector("[data-text-panel]").hidden = choice !== "text";
  }

  function syncColor(control, value) {
    if (!/^#[0-9a-f]{6}$/i.test(value)) return;
    control.querySelector("[data-color-hex]").value = value;
    control.querySelector("[data-color-picker]").value = value;
    control.querySelectorAll("[data-color-preset]").forEach(button => {
      button.setAttribute("aria-pressed", String(button.dataset.colorPreset.toLowerCase() === value.toLowerCase()));
    });
  }

  form.querySelectorAll("[data-field-controls]").forEach(syncFieldControls);

  form.addEventListener("click", event => {
    const button = event.target.closest("button");
    if (!button) return;
    const color = button.closest("[data-color-control]");
    if (color && button.hasAttribute("data-color-preset")) {
      syncColor(color, button.dataset.colorPreset);
      color.querySelector("[data-color-panel]").hidden = true;
      color.querySelector("[data-color-advanced]").setAttribute("aria-expanded", "false");
      updatePreview();
    } else if (color && button.hasAttribute("data-color-advanced")) {
      const panel = color.querySelector("[data-color-panel]");
      if (!panel.hidden && !color.querySelector("[data-color-hex]").reportValidity()) return;
      panel.hidden = !panel.hidden;
      button.setAttribute("aria-expanded", String(!panel.hidden));
    } else if (button.id === "add-back-field") {
      let id;
      do { id = `custom_${nextBackId++}`; }
      while (Array.from(backFields.children).some(item => item.dataset.backSlot === id));
      const item = field("back-field-template").content.firstElementChild.cloneNode(true);
      item.dataset.backSlot = id;
      item.querySelectorAll("[id], [name], [for]").forEach(element => {
        for (const attribute of ["id", "name", "for"]) {
          if (element.hasAttribute(attribute)) {
            element.setAttribute(attribute, element.getAttribute(attribute).replaceAll("__ID__", id));
          }
        }
      });
      item.querySelector('input[name="back_order"]').value = id;
      backFields.append(item);
      item.querySelectorAll("[data-field-controls]").forEach(syncFieldControls);
      item.querySelector("details").open = true;
      updatePreview();
    } else if (button.hasAttribute("data-remove-image")) {
      const kind = button.dataset.removeImage;
      const remove = field(`remove_${kind}`);
      remove.value = remove.value === "1" ? "" : "1";
      if (remove.value === "1") {
        field(`image_${kind}`).value = "";
        const reset = field(`reset_${kind}`);
        if (reset) reset.checked = false;
      }
      updateImage(kind);
    } else if (button.hasAttribute("data-back-action")) {
      const item = button.closest("[data-back-slot]");
      if (button.dataset.backAction === "remove") item.remove();
      updatePreview();
    }
  });

  function updateInputs(event) {
    const controls = event.target.closest("[data-field-controls]");
    if (controls) syncFieldControls(controls);
    const color = event.target.closest("[data-color-control]");
    if (color && (event.target.hasAttribute("data-color-picker") || event.target.hasAttribute("data-color-hex"))) {
      syncColor(color, event.target.value);
    }
    updatePreview();
  }

  [logo, icon].forEach(image => {
    image.onerror = () => { image.hidden = true; };
    image.onload = () => { image.hidden = false; };
  });

  function updateImage(kind) {
    if (temporaryUrls[kind]) URL.revokeObjectURL(temporaryUrls[kind]);
    const upload = field(`image_${kind}`).files[0];
    if (upload) temporaryUrls[kind] = URL.createObjectURL(upload);
    else delete temporaryUrls[kind];
    const reset = field(`reset_${kind}`);
    const removed = field(`remove_${kind}`).value === "1";
    field(`remove_button_${kind}`).textContent = removed ? "Rétablir l’image" : "Supprimer l’image";
    const fromConfig = reset?.checked || data.removed_images.includes(kind);
    const url = removed
      ? (kind === "icon" ? data.icon_builtin_url : "")
      : (temporaryUrls[kind] || (fromConfig ? data[`${kind}_default_url`] : imageUrls[kind]));
    if (kind === "logo") {
      if (url) logo.src = url;
      else { logo.removeAttribute("src"); logo.hidden = true; }
    } else if (kind === "icon") icon.src = url;
    else strip.style.backgroundImage = url ? `url("${url}")` : "none";
  }

  function updatePreview() {
    const card = field("apple-preview");
    card.style.backgroundColor = text("background_color");
    card.style.color = text("foreground_color");
    card.querySelectorAll(".apple-preview-label").forEach(element => {
      element.style.color = text("label_color");
    });
    field("preview-brand").textContent = text("organization_name");
    field("preview-brand").hidden = !field("show_logo_text").checked;
    field("preview-program").textContent = text("program_name");
    field("preview-description").textContent = text("program_description");
    const tracks = data.tracks.length ? data.tracks : [{id: "default", name: text("program_name")}];
    const objectives = tracks.map((track, index) => {
      const rewardIndex = data.rewards.findIndex(reward => (reward.track_id || "default") === track.id);
      const reward = data.rewards[rewardIndex];
      const pointsInput = field(`preview_points_${index}`);
      const points = Math.max(0, Number(pointsInput ? pointsInput.value : 0) || 0);
      const required = reward ? Number(reward.points_required) : 0;
      const remaining = reward ? Math.max(0, required - points) : null;
      const priorityInput = field(`track_${index}_priority`);
      const nameInput = field(`track_${index}_name`);
      const priority = Number(priorityInput ? priorityInput.value : 0) || 0;
      let message = String(points);
      let status = message;
      if (reward) {
        status = remaining === 0
          ? (reward.status_template_complete || "Récompense disponible !")
          : (reward.status_template || "{remaining} left!")
            .replaceAll("{remaining}", remaining)
            .replaceAll("{points}", points)
            .replaceAll("{points_required}", required);
        const enabled = field(`reward_${rewardIndex}_enabled`).checked;
        if (enabled) {
          if (remaining === 0) {
            message = text(`reward_${rewardIndex}_complete`);
          } else {
            const unit = text(`reward_${rewardIndex}_${remaining === 1 ? "singular" : "plural"}`);
            message = `${remaining * 2 > required ? "Encore" : "Plus que"} ${remaining} ${unit} !`;
          }
        } else {
          message = status;
        }
      }
      return {id: track.id, name: nameInput ? nameInput.value : (track.name || track.id),
        points, status, remaining, priority, index, message};
    });
    const byId = Object.fromEntries(objectives.map(objective => [objective.id, objective]));
    objectives.sort((a, b) => {
      if (a.remaining === null && b.remaining !== null) return 1;
      if (b.remaining === null && a.remaining !== null) return -1;
      return (a.remaining - b.remaining) || (b.priority - a.priority) || (a.index - b.index);
    });
    const values = {
      customer_first_name: "Camille", customer_last_name: "Dupont",
      customer_first_last: "Camille Dupont", customer_last_first: "Dupont Camille",
      customer_first_last_initial: "Camille D.", customer_last_first_initial: "Dupont C.",
      customer_initials: "C. D.", customer_email: "camille@example.com",
      customer_phone: "0600000000", customer_id: "exemple-client",
      customer_created_at: "01/01/2025", customer_points: "5",
      closest_objective: objectives[0].message, closest_track: objectives[0].name,
      second_objective: objectives[1]?.message || "", second_track: objectives[1]?.name || "",
      business_phone: text("business_phone").trim(), business_website: text("business_website").trim(),
    };
    for (const objective of objectives) {
      values[`track_points:${objective.id}`] = String(objective.points);
      values[`track_objective:${objective.id}`] = objective.message;
      values[`track_remaining:${objective.id}`] = objective.remaining === null ? "" : String(objective.remaining);
    }

    function configured(container, original) {
      const result = {...(original || {label: "", value: ""})};
      let changed = false;
      const controls = container.querySelectorAll("[data-field-controls]");
      for (const [index, part] of ["label", "value"].entries()) {
        const source = controls[index].querySelector("[data-source-value]").value;
        if (source !== "default") {
          changed = true;
          result[part] = source === "text"
            ? controls[index].querySelector("[data-text-value]").value : values[source];
        }
      }
      return original || changed ? result : null;
    }

    const defaults = {
      primary: {label: text("apple_wallet_member_label"), value: objectives[0].message},
      secondary: objectives[1] ? {label: objectives[1].name, value: objectives[1].message} : null,
      back_customer_id: {label: "Customer ID", value: values.customer_id},
      back_member: {label: text("apple_wallet_member_label"), value: values.customer_first_last},
      back_business_phone: values.business_phone ? {label: "Phone", value: values.business_phone} : null,
      back_business_website: values.business_website ? {label: "Website", value: values.business_website} : null,
    };
    for (const track of tracks) {
      const objective = byId[track.id];
      defaults[`back_track:${track.id}`] = {label: objective.name, value: `${objective.points} — ${objective.status}`};
    }
    const back = field("preview-back");
    back.replaceChildren();
    for (const slot of ["primary", "secondary"]) {
      const result = configured(form.querySelector(`[data-front-slot="${slot}"]`), defaults[slot]);
      field(slot === "primary" ? "preview-label" : "preview-secondary-label").textContent = result?.label || "";
      field(slot === "primary" ? "preview-primary" : "preview-secondary").textContent = result?.value || "";
    }
    for (const item of backFields.children) {
      const result = configured(item, defaults[item.dataset.backSlot] || null);
      if (result) {
        const container = document.createElement("div");
        const label = document.createElement("strong");
        label.textContent = result.label;
        const value = document.createElement("div");
        value.textContent = result.value;
        container.append(label, value);
        back.append(container);
      }
    }
  }

  ["icon", "logo", "strip"].forEach(kind => {
    field(`image_${kind}`).addEventListener("change", () => {
      if (field(`image_${kind}`).files.length) {
        field(`remove_${kind}`).value = "";
        const reset = field(`reset_${kind}`);
        if (reset) reset.checked = false;
      }
      updateImage(kind);
    });
    const reset = field(`reset_${kind}`);
    if (reset) reset.addEventListener("change", () => {
      if (reset.checked) {
        field(`remove_${kind}`).value = "";
        field(`image_${kind}`).value = "";
      }
      updateImage(kind);
    });
    updateImage(kind);
  });
  form.addEventListener("input", updateInputs);
  form.addEventListener("change", updateInputs);
  updatePreview();
  field("save-apple-appearance").disabled = false;
})();
