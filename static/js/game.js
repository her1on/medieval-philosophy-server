document.addEventListener("DOMContentLoaded", () => {
  const map = document.querySelector("[data-campus-map]");
  const student = document.querySelector("[data-student]");
  const status = document.querySelector("[data-map-status]");
  const markers = document.querySelectorAll("[data-map-marker]");
  const choiceCard = document.querySelector("[data-choice-card]");
  const travelForm = document.querySelector("[data-travel-form]");

  const moveStudent = (x, y, message = "Ученик идет...") => {
    if (!student) return;

    student.style.setProperty("--student-x", `${x}%`);
    student.style.setProperty("--student-y", `${y}%`);
    student.classList.add("walking");

    if (status) status.textContent = message;

    window.setTimeout(() => {
      student.classList.remove("walking");
      if (status && message === "Ученик идет...") {
        status.textContent = "Выберите локацию или кликните по другой точке карты.";
      }
    }, 700);
  };

  const selectMarker = (marker) => {
    markers.forEach((item) => item.classList.remove("selected"));
    marker.classList.add("selected");

    if (choiceCard && travelForm) {
      choiceCard.hidden = false;
      choiceCard.querySelector("[data-choice-role]").textContent = marker.dataset.cardRole;
      choiceCard.querySelector("[data-choice-title]").textContent = marker.dataset.cardTitle;
      choiceCard.querySelector("[data-choice-meta]").textContent = marker.dataset.cardMeta;
      choiceCard.querySelector("[data-choice-topic]").textContent = marker.dataset.cardTopic;
      choiceCard.querySelector("[data-choice-button]").textContent = marker.dataset.buttonLabel;
      travelForm.action = marker.dataset.action;
      travelForm.dataset.targetX = marker.dataset.targetX;
      travelForm.dataset.targetY = marker.dataset.targetY;

      const targetX = Number(marker.dataset.targetX || marker.dataset.entryX || 50);
      choiceCard.classList.toggle("card-left", targetX > 56);
    }

    if (status) {
      if (marker.dataset.markerKind === "hint") {
        status.textContent = `Выбрано место подсказки: ${marker.dataset.cardTitle}.`;
      } else {
        status.textContent = `Выбран философ: ${marker.dataset.cardTitle}.`;
      }
    }
  };

  if (map) {
    map.addEventListener("click", (event) => {
      if (event.target.closest(".map-character-form, .map-location-hotspot, button, a, textarea, .map-choice-card")) {
        return;
      }

      const rect = map.getBoundingClientRect();
      const x = ((event.clientX - rect.left) / rect.width) * 100;
      const y = ((event.clientY - rect.top) / rect.height) * 100;
      moveStudent(Math.max(3, Math.min(97, x)), Math.max(5, Math.min(95, y)));
    });
  }

  markers.forEach((marker) => {
    marker.addEventListener("click", () => {
      selectMarker(marker);
    });
  });

  if (travelForm) {
    travelForm.addEventListener("submit", (event) => {
      event.preventDefault();

      const targetX = Number(travelForm.dataset.targetX || 50);
      const targetY = Number(travelForm.dataset.targetY || 50);
      moveStudent(targetX, targetY, "Ученик идет к выбранной точке...");

      window.setTimeout(() => {
        travelForm.submit();
      }, 720);
    });
  }
});
