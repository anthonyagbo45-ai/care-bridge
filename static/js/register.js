// Show only the fields that apply to the chosen role, so nobody sees two
// hospital questions at once. Server-side validation still enforces every
// requirement; this only removes confusion. Without JS all fields show.
(function () {
  var roleInputs = document.querySelectorAll('input[name="role"]');
  if (!roleInputs.length) return;
  function roleValue() {
    var checked = document.querySelector('input[name="role"]:checked');
    return checked ? checked.value : "STAFF";
  }
  function toggle(name, show) {
    var wrap = document.querySelector('[data-field="' + name + '"]');
    if (wrap) wrap.hidden = !show;
  }
  function update() {
    var value = roleValue();
    // One hospital section for every role: choose from the admin's list,
    // or type the name if it is not there yet.
    toggle("hospital", true);
    toggle("hospital_name", true);
    toggle("registration_number", value !== "STAFF");
    var regHelp = document.querySelector('[data-help-for="registration_number"]');
    if (regHelp) {
      var bodies = {
        DOCTOR: "Your medical registration number. The owner verifies it before you can access cases.",
        NURSE: "Your NMCN registration number. The owner verifies it before you can access cases.",
        CHO: "Your CHPRBN registration number. The owner verifies it before you can access cases.",
        CHEW: "Your CHPRBN registration number. The owner verifies it before you can access cases."
      };
      if (bodies[value]) regHelp.textContent = bodies[value];
    }
    toggle("specialty", value === "DOCTOR");
    var specialty = document.getElementById("id_specialty");
    toggle("specialty_detail", value === "DOCTOR" && specialty && specialty.value === "OTHER");
  }
  roleInputs.forEach(function (input) { input.addEventListener("change", update); });
  var specialty = document.getElementById("id_specialty");
  if (specialty) specialty.addEventListener("change", update);
  update();
})();
