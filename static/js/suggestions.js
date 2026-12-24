/* Care Bridge typing suggestions (offline, same-origin, no data leaves
   the device). Optional help only: suggestions appear while typing in
   the complaint / allergies / medications boxes and are inserted only
   when the user taps or selects one. Free typing is never blocked and
   text is never changed silently.
   Behaviour: the current segment is the text after the last comma or
   new line. Choosing a suggestion replaces that segment with the
   suggestion followed by ", " so the user can keep typing the next
   item ("None known" gets no trailing comma). */
(function () {
  "use strict";

  var LISTS = {
    complaint: [
      "Fever",
      "Cough",
      "Abdominal pain",
      "Headache",
      "Vomiting",
      "Diarrhoea",
      "Chest pain",
      "Difficulty breathing",
      "Convulsions",
      "Bleeding",
      "Injury / trauma",
      "Labour pains",
      "Weakness",
      "Dizziness",
      "Swelling of legs",
      "Yellow eyes (jaundice)",
      "Painful urination",
      "Vaginal bleeding",
      "Reduced fetal movement",
      "Unconscious / not responding",
      "Severe malaria suspected",
      "High blood pressure",
      "Wound infection",
      "Snake bite",
    ],
    allergies: [
      "None known",
      "Penicillin",
      "Sulfonamides (Septrin)",
      "NSAIDs (e.g. diclofenac, ibuprofen)",
      "Aspirin",
      "Cephalosporins",
      "Peanuts",
      "Eggs",
      "Latex",
      "Chloroquine",
    ],
    medications: [
      "Paracetamol",
      "Artemether-lumefantrine (Coartem)",
      "Amoxicillin",
      "Metronidazole (Flagyl)",
      "ORS (oral rehydration salts)",
      "Zinc",
      "Ceftriaxone",
      "Gentamicin",
      "Ampicillin",
      "Ciprofloxacin",
      "Doxycycline",
      "Amlodipine",
      "Lisinopril",
      "Metformin",
      "Glibenclamide",
      "Salbutamol inhaler",
      "Ferrous sulfate (iron)",
      "Folic acid",
      "Vitamin A",
      "Diazepam",
      "Magnesium sulfate",
      "Oxytocin",
      "Misoprostol",
      "Anti-snake venom",
    ],
  };

  function segmentOf(field) {
    var upto = field.value.slice(0, field.selectionStart);
    var cut = Math.max(upto.lastIndexOf(","), upto.lastIndexOf("\n"));
    return { start: cut + 1, text: upto.slice(cut + 1) };
  }

  function attach(field) {
    var list = LISTS[field.getAttribute("data-suggestions")];
    if (!list) return;

    var box = document.createElement("div");
    box.className = "suggestions";
    box.setAttribute("role", "listbox");
    box.hidden = true;
    field.parentNode.insertBefore(box, field.nextSibling);
    field.setAttribute("aria-expanded", "false");
    field.setAttribute("autocomplete", "off");

    var items = [];
    var active = -1;

    function close() {
      box.hidden = true;
      box.innerHTML = "";
      items = [];
      active = -1;
      field.setAttribute("aria-expanded", "false");
    }

    function choose(value) {
      var seg = segmentOf(field);
      var before = field.value.slice(0, seg.start);
      var after = field.value.slice(field.selectionStart);
      var insert = value === "None known" ? value : value + ", ";
      field.value = before + insert + after;
      var pos = (before + insert).length;
      field.focus();
      field.setSelectionRange(pos, pos);
      close();
    }

    function render() {
      var typed = segmentOf(field).text.trim().toLowerCase();
      if (typed.length < 2) return close();
      var matches = list
        .filter(function (item) {
          return item.toLowerCase().indexOf(typed) !== -1;
        })
        .slice(0, 6);
      if (!matches.length) return close();
      box.innerHTML = "";
      items = matches.map(function (item, index) {
        var option = document.createElement("button");
        option.type = "button";
        option.className = "suggestion-option";
        option.setAttribute("role", "option");
        option.textContent = item;
        option.addEventListener("mousedown", function (event) {
          event.preventDefault();
          choose(item);
        });
        option.addEventListener("mousemove", function () {
          setActive(index);
        });
        box.appendChild(option);
        return option;
      });
      active = -1;
      box.hidden = false;
      field.setAttribute("aria-expanded", "true");
    }

    function setActive(index) {
      active = index;
      items.forEach(function (option, i) {
        option.classList.toggle("suggestion-active", i === active);
        option.setAttribute("aria-selected", i === active ? "true" : "false");
      });
    }

    field.addEventListener("input", render);
    field.addEventListener("blur", function () {
      window.setTimeout(close, 150);
    });
    field.addEventListener("keydown", function (event) {
      if (box.hidden) return;
      if (event.key === "ArrowDown" || event.key === "ArrowUp") {
        event.preventDefault();
        var next =
          event.key === "ArrowDown"
            ? Math.min(active + 1, items.length - 1)
            : Math.max(active - 1, 0);
        setActive(next);
      } else if (event.key === "Enter" && active >= 0) {
        event.preventDefault();
        choose(items[active].textContent);
      } else if (event.key === "Escape") {
        close();
      }
    });
  }

  document.addEventListener("DOMContentLoaded", function () {
    var fields = document.querySelectorAll("[data-suggestions]");
    for (var i = 0; i < fields.length; i += 1) attach(fields[i]);
  });
})();
