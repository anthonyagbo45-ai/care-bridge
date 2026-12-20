// Progressive enhancement only: without JavaScript the acknowledgement
// checkbox stays visible and the server enforces it for off-duty doctors.
(function () {
  var select = document.getElementById("id_doctor");
  var dataEl = document.getElementById("doctor-availability-data");
  var ack = document.getElementById("off-duty-acknowledgement");
  var warning = document.getElementById("doctor-availability-warning");
  if (!select || !dataEl || !ack || !warning) return;
  var availability = {};
  try { availability = JSON.parse(dataEl.textContent); } catch (e) { return; }
  function update() {
    var info = availability[select.value];
    if (!info) { ack.hidden = true; warning.hidden = true; return; }
    ack.hidden = info.status !== "OFF_DUTY";
    if (info.status === "BUSY") {
      warning.textContent = "This doctor is " + info.label.toLowerCase() +
        (info.note ? " (" + info.note + ")" : "") +
        " and may respond more slowly than usual.";
      warning.hidden = false;
    } else if (info.status === "OFF_DUTY") {
      warning.textContent = "This doctor is " + info.label.toLowerCase() +
        (info.note ? " (" + info.note + ")" : "") +
        ". You can still send the case, but please acknowledge below.";
      warning.hidden = false;
    } else {
      warning.hidden = true;
    }
  }
  select.addEventListener("change", update);
  update();
})();
