(function(){
  const today = getTodayDate();

    const el = document.querySelector('input[name="date"]');

    if (el) {
        el.min = today;

        if (!el.value) {
            el.value = today;
        }
    }
  })();
  const pkg = document.getElementById('packageSelect');
  const endDateDiv = document.getElementById('endDateContainer');

  // CENTRALIZED CONFIG
  const PRICING = {
    DEMO_DAY: 0,
    SINGLE_DAY: 750,
    MONTHLY_PACKAGE: 9000,
    CUSTOM_PACKAGE_BASE: 9000
  };

  const GROUP_DISCOUNTS = {
    1: 0,
    2: 6,
    3: 11,
    4: 16,
    5: 21
};

  // Smart weekday validation based on selected Start Date
  const dayCheckboxes = document.querySelectorAll('.class-day');
  const selectedDaysPreview = document.getElementById('selectedDaysPreview');
  const selectedDaysInput = document.getElementById('selectedDaysInput');
  const feeInput = document.getElementById('feeInput');

  function updateAllowedDays() {
    const startDateInput = document.querySelector('input[name="date"]');
    const endDateInput = document.querySelector('input[name="end_date"]');

    if (!startDateInput || !startDateInput.value) return;

    const selectedDate = new Date(startDateInput.value + 'T00:00:00');

    const days = [
      'Sunday',
      'Monday',
      'Tuesday',
      'Wednesday',
      'Thursday',
      'Friday',
      'Saturday'
    ];

    const allowedDay = days[selectedDate.getDay()];

    if (pkg.value === 'Single' || pkg.value === 'Demo') {
      dayCheckboxes.forEach(cb => {
        cb.checked = false;

        if (cb.value === allowedDay) {
          cb.disabled = false;
          cb.checked = true;
          selectedDaysInput.value = allowedDay;
        } else {
          cb.disabled = true;
        }
      });

      endDateDiv.style.display = 'none';
    }
    else {
      dayCheckboxes.forEach(cb => {
        cb.disabled = false;
      });

      endDateDiv.style.display = 'block';

      if (['Monthly', '3_months', '6_months', '9_months', '12_months'].includes(pkg.value)) {
        const autoEndDate = new Date(selectedDate);
        let m = 1;
        if (pkg.value === '3_months') m = 3;
        if (pkg.value === '6_months') m = 6;
        if (pkg.value === '9_months') m = 9;
        if (pkg.value === '12_months') m = 12;
        autoEndDate.setMonth(autoEndDate.getMonth() + m);
        autoEndDate.setDate(autoEndDate.getDate() - 1);

        endDateInput.value = formatDate(autoEndDate);
        
        if (['3_months', '6_months', '9_months', '12_months'].includes(pkg.value)) {
            endDateInput.readOnly = true;
            endDateInput.style.pointerEvents = 'none';
        } else {
            endDateInput.readOnly = false;
            endDateInput.style.pointerEvents = 'auto';
        }
      }
      else if (pkg.value === 'Custom') {
        endDateInput.value = startDateInput.value;
      }
    }

    updateSelectedDays();
  }


  function updateSelectedDays() {
    const selected = [];
    const personsInput = document.getElementById('personsInput');
    const persons = Number(personsInput?.value || 1);

    dayCheckboxes.forEach(cb => {
      if (cb.checked) {
        selected.push(cb.value);
      }
    });

    if (['Monthly', '3_months', '6_months', '9_months', '12_months'].includes(pkg.value) && selected.length > 3) {
      alert('Maximum 3 class days allowed');

      const lastChecked = selected[selected.length - 1];

      dayCheckboxes.forEach(cb => {
        if (cb.value === lastChecked) {
          cb.checked = false;
        }
      });

      return updateSelectedDays();
    }

    // Insert: Monthly package must have 2 or 3 days
    if (['Monthly', '3_months', '6_months', '9_months', '12_months'].includes(pkg.value) && selected.length === 1) {
      feeInput.value = '';
      feeInput.placeholder = pkg.value === 'Monthly' ? 'Select 2 or 3 class days' : 'Select exactly 3 class days';
      return;
    }
    if (['3_months', '6_months', '9_months', '12_months'].includes(pkg.value) && selected.length === 2) {
      feeInput.value = '';
      feeInput.placeholder = 'Select exactly 3 class days';
      return;
    }

    if (pkg.value === 'Custom' && selected.length > 5) {
      alert('Maximum 5 class days allowed for Custom package');

      const lastChecked = selected[selected.length - 1];

      dayCheckboxes.forEach(cb => {
        if (cb.value === lastChecked) {
          cb.checked = false;
        }
      });

      return updateSelectedDays();
    }

    selectedDaysInput.value = selected.join(', ');

    selectedDaysPreview.innerText = selected.length
      ? selected.join(', ')
      : 'No days selected';

    if (persons > 5) {
      alert('Maximum 5 persons allowed.');

      if (personsInput) {
        personsInput.value = 5;
      }

      return updateSelectedDays();
    }

    const discountMap = {
        1: 0,
        2: 6,
        3: 11,
        4: 16,
        5: 21
    };

    const discountPercent = discountMap[persons] || 0;
    let finalFee = 0;
    let quote = null;
    let sessionCount = 1;
    let totalClasses = 0;

    if (typeof PricingEngine !== 'undefined') {
      if (pkg.value === 'Demo') {
        sessionCount = 1;
        quote = PricingEngine.getPackageQuote('demo', persons);
        finalFee = quote.totalBatchPrice;
      }
      else if (pkg.value === 'Single') {
        sessionCount = 1;
        quote = PricingEngine.getPackageQuote('single', persons);
        finalFee = quote.totalBatchPrice;
      }
      else if (pkg.value === 'Monthly') {
        if (selected.length < 2 || selected.length > 3) {
          feeInput.value = '';
          feeInput.placeholder = 'Select 2 or 3 class days';
          const perSwimmerEl = document.getElementById('bookingPerSwimmerShare');
          if (perSwimmerEl) perSwimmerEl.style.display = 'none';
          return;
        }
        sessionCount = selected.length === 2 ? 8 : 12;
        const pkgKey = selected.length === 2 ? 'monthly_2d' : 'monthly_3d';
        quote = PricingEngine.getPackageQuote(pkgKey, persons);
        finalFee = quote.totalBatchPrice;
      }
      else if (pkg.value === '3_months') {
        if (selected.length !== 3) {
          feeInput.value = '';
          feeInput.placeholder = 'Select exactly 3 class days';
          const perSwimmerEl = document.getElementById('bookingPerSwimmerShare');
          if (perSwimmerEl) perSwimmerEl.style.display = 'none';
          return;
        }
        sessionCount = 36;
        quote = PricingEngine.getPackageQuote('3_months', persons);
        finalFee = quote.totalBatchPrice;
      }
      else if (['6_months', '9_months', '12_months'].includes(pkg.value)) {
        if (selected.length !== 3) {
          feeInput.value = '';
          feeInput.placeholder = 'Select exactly 3 class days';
          const perSwimmerEl = document.getElementById('bookingPerSwimmerShare');
          if (perSwimmerEl) perSwimmerEl.style.display = 'none';
          return;
        }
        const mCount = { '6_months': 6, '9_months': 9, '12_months': 12 }[pkg.value] || 6;
        sessionCount = mCount * 12;
        quote = PricingEngine.getPackageQuote(pkg.value, persons, { customBasePrice: 6000 * mCount });
        finalFee = quote.totalBatchPrice;
      }
      else if (pkg.value === 'Custom') {
        const startDateInput = document.querySelector('input[name="date"]');
        const endDateInput = document.querySelector('input[name="end_date"]');

        if (!startDateInput.value || !endDateInput.value || selected.length === 0) {
          feeInput.value = 0;
          feeInput.placeholder = '';
          const perSwimmerEl = document.getElementById('bookingPerSwimmerShare');
          if (perSwimmerEl) perSwimmerEl.style.display = 'none';
          return;
        }

        const start = new Date(startDateInput.value + 'T00:00:00');
        const end = new Date(endDateInput.value + 'T00:00:00');

        const durationDays =
          Math.floor((end - start) / (1000 * 60 * 60 * 24)) + 1;

        if (durationDays < 1) {
          feeInput.value = 0;
          feeInput.placeholder = 'End date cannot be earlier than start date';
          const perSwimmerEl = document.getElementById('bookingPerSwimmerShare');
          if (perSwimmerEl) perSwimmerEl.style.display = 'none';
          return;
        }

        if (durationDays > 60) {
          feeInput.value = '';
          feeInput.placeholder = 'Maximum 60 days allowed';
          const perSwimmerEl = document.getElementById('bookingPerSwimmerShare');
          if (perSwimmerEl) perSwimmerEl.style.display = 'none';
          return;
        }

        const dayMap = {
          'Sunday': 0, 'Monday': 1, 'Tuesday': 2, 'Wednesday': 3,
          'Thursday': 4, 'Friday': 5, 'Saturday': 6
        };
        const selectedDayIndexes = selected.map(day => dayMap[day]);
        totalClasses = 0;
        const current = new Date(start);
        while (current <= end) {
          if (selectedDayIndexes.includes(current.getDay())) {
            totalClasses++;
          }
          current.setDate(current.getDate() + 1);
        }

        sessionCount = totalClasses;

        if (totalClasses === 0) {
          feeInput.value = 0;
          feeInput.placeholder = '0 sessions in selected range';
          const perSwimmerEl = document.getElementById('bookingPerSwimmerShare');
          if (perSwimmerEl) perSwimmerEl.style.display = 'none';
          return;
        }

        const customRate = (window.SWIMTRACK_PRICING_CONFIG && window.SWIMTRACK_PRICING_CONFIG.base_prices && window.SWIMTRACK_PRICING_CONFIG.base_prices.custom) || 750;
        if (typeof PricingEngine !== 'undefined') {
          quote = PricingEngine.getPackageQuote('custom', persons, { customBasePrice: totalClasses * customRate, sessionCount: totalClasses });
          finalFee = quote.totalBatchPrice;
        } else {
          const mult = { 1: 1.0, 2: 1.7, 3: 2.3, 4: 2.8, 5: 3.2 }[persons] || 1.0;
          finalFee = Math.round(totalClasses * customRate * mult);
        }
      }
    }

    feeInput.placeholder = '';
    feeInput.value = finalFee;

    const perSwimmerEl = document.getElementById('bookingPerSwimmerShare');
    const bookingGroupHint = document.getElementById('bookingGroupHint');
    if (bookingGroupHint) {
      if (quote && quote.isGroup) {
        bookingGroupHint.innerText = `(${persons} swimmers • ${quote.savingsPerPersonPercent}% group discount applied)`;
      } else {
        bookingGroupHint.innerText = `(1-5 persons, group scaling up to 36% OFF)`;
      }
    }
    if (perSwimmerEl) {
      if (finalFee > 0) {
        perSwimmerEl.style.display = 'block';
        perSwimmerEl.style.color = '#10b981';

        const customRate = (window.SWIMTRACK_PRICING_CONFIG && window.SWIMTRACK_PRICING_CONFIG.base_prices && window.SWIMTRACK_PRICING_CONFIG.base_prices.custom) || 750;

        if (quote && quote.isGroup) {
          const perPersonSession = sessionCount > 0 ? Math.round(quote.pricePerPerson / sessionCount) : quote.pricePerPerson;
          perSwimmerEl.innerHTML = `<i class="fa-solid fa-users me-1"></i> ₹${perPersonSession.toLocaleString('en-IN')} / session per swimmer &bull; ${quote.savingsPerPersonPercent}% group savings applied`;
        } else if (pkg && pkg.value === 'Custom') {
          perSwimmerEl.innerHTML = `<i class="fa-solid fa-circle-info me-1"></i> ₹${customRate.toLocaleString('en-IN')} / session &bull; ${sessionCount} sessions`;
        } else {
          const perSession = sessionCount > 0 ? Math.round(finalFee / sessionCount) : finalFee;
          if (sessionCount > 1) {
            perSwimmerEl.innerHTML = `<i class="fa-solid fa-circle-info me-1"></i> ₹${perSession.toLocaleString('en-IN')} / session &bull; ${sessionCount} sessions`;
          } else {
            perSwimmerEl.innerHTML = `<i class="fa-solid fa-circle-info me-1"></i> ₹${perSession.toLocaleString('en-IN')} / session`;
          }
        }
      } else {
        perSwimmerEl.style.display = 'none';
      }
    }
  }


function handlePackageChange() {
  dayCheckboxes.forEach(cb => {
    cb.checked = false;
  });

  updateAllowedDays();
}

const startDateInput = document.querySelector('input[name="date"]');

const timeSelect = document.getElementById('timeSelect');


function generateTimeSlots() {
  if (!timeSelect) return;

  // Keep track of the previously selected value if any
  const previousValue = timeSelect.dataset.selectedValue || timeSelect.value || '';

  timeSelect.innerHTML = '';

  const selectedDateInput = document.querySelector('input[name="date"]');
  const selectedDate = selectedDateInput ? selectedDateInput.value : '';

  const now = new Date();

  // Check if a trainer is selected
  const coachSelect = document.getElementById('coachSelect');
  const selectedTrainer = coachSelect ? coachSelect.value : '';
  
  if (!selectedTrainer) {
    const option = document.createElement('option');
    option.value = '';
    option.textContent = '-- Please select a coach first --';
    option.disabled = true;
    option.selected = true;
    timeSelect.appendChild(option);
    return;
  }
  
  let allowedSlots = null;
  if (selectedTrainer && coachSelect) {
    const selectedOption = coachSelect.options[coachSelect.selectedIndex];
    const slotsAttr = selectedOption ? selectedOption.getAttribute('data-slots') : '';
    if (slotsAttr && slotsAttr.trim()) {
      try {
        allowedSlots = JSON.parse(slotsAttr);
      } catch (e) {
        console.error("Error parsing trainer slots:", e);
      }
    }
  }

  const startHour = 6;
  const endHour = 21;
  const isToday = selectedDate === getTodayDate();
  const timeSlotHelp = document.getElementById('timeSlotHelp');
  if (timeSlotHelp) {
    timeSlotHelp.classList.add('d-none');
    const spanEl = timeSlotHelp.querySelector('span');
    if (spanEl) spanEl.textContent = '';
  }

  for (let hour = startHour; hour <= endHour; hour++) {
    for (let min of [0, 15, 30, 45]) {

      if (hour === endHour && min > 0) {
        continue;
      }

      const slotDate = new Date();

      if (selectedDate) {
        slotDate.setFullYear(
          Number(selectedDate.split('-')[0]),
          Number(selectedDate.split('-')[1]) - 1,
          Number(selectedDate.split('-')[2])
        );
      }

      slotDate.setHours(hour, min, 0, 0);

      // Skip slots that have already passed today
      if (isToday && slotDate <= now) {
        continue;
      }

      const displayHour = hour % 12 || 12;
      const displayMin = String(min).padStart(2, '0');
      const ampm = hour >= 12 ? 'PM' : 'AM';

      const label = `${String(displayHour).padStart(2, '0')}:${displayMin} ${ampm}`;

      // Filter strictly by the selected trainer's allowed slots
      if (!allowedSlots || !Array.isArray(allowedSlots) || !allowedSlots.includes(label)) {
        continue;
      }

      const option = document.createElement('option');
      option.value = label;
      option.textContent = label;

      timeSelect.appendChild(option);
    }
  }

  if (timeSelect.options.length === 0) {
    const option = document.createElement('option');
    option.value = '';
    option.textContent = isToday
      ? '-- All slots for today have passed. Select a future date --'
      : '-- No slots available for this coach --';
    option.disabled = true;
    option.selected = true;
    timeSelect.appendChild(option);
    timeSelect.value = '';
    if (timeSlotHelp) {
      const spanEl = timeSlotHelp.querySelector('span');
      if (spanEl) {
        spanEl.textContent = isToday
          ? 'No upcoming time slots remain for today. Please select tomorrow or a future start date.'
          : 'This coach has no available slots on the selected date. Please pick another coach or date.';
      }
      timeSlotHelp.classList.remove('d-none');
    }
  } else {
    // Try to restore previous selection if valid
    let restored = false;
    if (previousValue) {
      const match = [...timeSelect.options].find(opt => opt.value === previousValue && !opt.disabled);
      if (match) {
        match.selected = true;
        restored = true;
      }
    }
    if (!restored) {
      const enabledOption = [...timeSelect.options].find(opt => !opt.disabled);
      if (enabledOption) {
        enabledOption.selected = true;
      }
    }
  }
}


function handleStartDateChange() {
  updateAllowedDays();
  generateTimeSlots();
  checkLocationConflict();

  if (pkg && pkg.value === 'Custom' && startDateInput && endDateInput) {
    const start = new Date(startDateInput.value + 'T00:00:00');

    if (!isNaN(start)) {
      const maxEndDate = new Date(start);
      maxEndDate.setDate(maxEndDate.getDate() + 59);

      endDateInput.max = formatDate(maxEndDate);

      if (endDateInput.value && endDateInput.value > endDateInput.max) {
        endDateInput.value = endDateInput.max;
      }
    }
  }
}

const endDateInput = document.querySelector('input[name="end_date"]');
const personsInput = document.getElementById('personsInput');


function initializeBookingEventListeners() {

  if (pkg) {
    pkg.addEventListener('change', handlePackageChange);
  }

  if (startDateInput) {
    startDateInput.addEventListener('change', handleStartDateChange);
  }

  if (endDateInput) {
    endDateInput.addEventListener('change', updateSelectedDays);
    endDateInput.addEventListener('input', updateSelectedDays);
  }

  if (personsInput) {
    personsInput.addEventListener('input', updateSelectedDays);
    personsInput.addEventListener('change', updateSelectedDays);
  }

  if (dayCheckboxes.length > 0) {
    dayCheckboxes.forEach(cb => {
      cb.addEventListener('change', updateSelectedDays);
    });
  }

    const locationInput = document.querySelector('input[name="location"]');

  const coachSelect = document.getElementById('coachSelect');
  if (coachSelect) {
    coachSelect.addEventListener('change', generateTimeSlots);
  }

  if (timeSelect) {
    timeSelect.addEventListener('change', () => {
      timeSelect.dataset.selectedValue = timeSelect.value;
    });
    timeSelect.addEventListener('change', checkLocationConflict);
  }

  if (startDateInput) {
    startDateInput.addEventListener('change', checkLocationConflict);
  }

  if (locationInput) {
    locationInput.addEventListener('input', checkLocationConflict);
    locationInput.addEventListener('change', checkLocationConflict);
  }
}

initializeBookingEventListeners();
updateAllowedDays();
generateTimeSlots();
const tabBookings = document.getElementById('tabBookings');
const tabBook = document.getElementById('tabBook');
const tabCalendar = document.getElementById('tabCalendar');

const bookingsSection = document.getElementById('bookingsSection');
const bookSlotSection = document.getElementById('bookSlotSection');
const calendarSection = document.getElementById('calendarSection');

const calendarMonthInput = document.getElementById('calendarMonthInput');
const calendarGrid = document.getElementById('calendarGrid');
// const swimmerRows = document.querySelectorAll('.swimmer-row');
const studentSelect = document.getElementById('studentSelect');


function checkLocationConflict() {
  // Trainer availability is global. Check every booking regardless of owner.
  const bookings = window.allBookingsData || window.bookingsData || [];
  if (!Array.isArray(bookings) || bookings.length === 0) {
    return;
  }
  const dateInput = document.querySelector('input[name="date"]');
  const locationInput = document.querySelector('input[name="location"]');
  const timeSelect = document.getElementById('timeSelect');
  const confirmBookingBtn = document.getElementById('confirmBookingBtn');
  const warning = document.getElementById('locationConflictWarning');

  if (!dateInput || !locationInput || !timeSelect || !confirmBookingBtn || !warning) {
    return;
  }

  const selectedDate = (dateInput.value || '').trim();
  const selectedTime = (timeSelect.value || '').trim();
  const selectedLocation = (locationInput.value || '').trim().toLowerCase();

  // Helper to convert "06:30 AM" to minutes since midnight
  function parseTimeToMinutes(t) {
    if (!t) return null;
    // Expects format "hh:mm AM/PM"
    const match = t.match(/^(\d{1,2}):(\d{2})\s*(AM|PM)$/i);
    if (!match) return null;
    let hour = parseInt(match[1], 10);
    const min = parseInt(match[2], 10);
    const ampm = match[3].toUpperCase();
    if (ampm === 'PM' && hour !== 12) hour += 12;
    if (ampm === 'AM' && hour === 12) hour = 0;
    return hour * 60 + min;
  }

  // Hide warning and info if not all required fields
  if (!selectedDate || !selectedTime || !selectedLocation) {
    warning.style.display = 'none';
    const info = document.getElementById('groupSessionInfo');
    if (info) info.style.display = 'none';
    updateSwimmerBookingState();
    return;
  }

  const selectedTimeMinutes = parseTimeToMinutes(selectedTime);
  if (selectedTimeMinutes === null) {
    warning.style.display = 'none';
    const info = document.getElementById('groupSessionInfo');
    if (info) info.style.display = 'none';
    updateSwimmerBookingState();
    return;
  }

  const selectedTrainer = (document.getElementById('coachSelect')?.value || '').trim();

  let locationConflict = false;
  let groupSwimmers = new Set();

  for (const booking of bookings) {
    if (!selectedTrainer || booking.trainer_username !== selectedTrainer) continue;
    
    // Use calendar_dates (array) if present, else skip
    const calendarDates = Array.isArray(booking.calendar_dates) ? booking.calendar_dates : [];
    if (!calendarDates.includes(selectedDate)) continue;
    const bookingTime = String(booking.time || '').trim();
    const bookingTimeMinutes = parseTimeToMinutes(bookingTime);
    if (bookingTimeMinutes === null) continue;
    const minuteDiff = Math.abs(bookingTimeMinutes - selectedTimeMinutes);
    if (minuteDiff >= 60) continue; // Only check if time diff is less than 60
    const bookingLocation = String(booking.location || '').trim().toLowerCase();
    const isSameLocation = bookingLocation.includes(selectedLocation) || selectedLocation.includes(bookingLocation);
    if (!isSameLocation) {
      // Location conflict
      locationConflict = true;
      break;
    } else {
      // Same location, group session
      if (booking.student) {
        groupSwimmers.add(booking.student);
      }
    }
  }

  // Remove current swimmer (if present) from groupSwimmers (i.e., don't show own name)
  // Only used for group session info, not for location conflict detection.
  const studentSelect = document.getElementById('studentSelect');
  let currentSwimmer = '';
  if (studentSelect) {
    if (studentSelect.tagName === 'INPUT') {
      currentSwimmer = studentSelect.value.trim();
    } else if (studentSelect.tagName === 'SELECT') {
      currentSwimmer = studentSelect.value.trim();
    }
  }
  if (currentSwimmer) groupSwimmers.delete(currentSwimmer);

  const info = document.getElementById('groupSessionInfo');
  const step1NextBtn = document.getElementById('step1NextBtn');

  if (locationConflict) {
    warning.style.display = 'block';
    confirmBookingBtn.disabled = true;
    if (step1NextBtn) step1NextBtn.disabled = true;
    // Hide group info if present
    if (info) info.style.display = 'none';
    return;
  } else {
    warning.style.display = 'none';
    confirmBookingBtn.disabled = false;
    if (step1NextBtn) step1NextBtn.disabled = false;

    // Show info about group swimmers if any
    if (groupSwimmers.size > 0) {
      // Create or update info alert
      let infoAlert = info;
      if (!infoAlert) {
        // Insert after warning
        infoAlert = document.createElement('div');
        infoAlert.id = 'groupSessionInfo';
        infoAlert.className = 'alert alert-info mt-2';
        warning.parentNode.insertBefore(infoAlert, warning.nextSibling);
      }
      infoAlert.style.display = 'block';
      const names = Array.from(groupSwimmers);
      if (names.length === 1) {
        infoAlert.textContent = `You are swimming along with ${names[0]}.`;
      } else if (names.length > 1) {
        infoAlert.textContent = `You are swimming along with ${names[0]}, ${names[1]} and ${names.length - 2} others.`;
      }
    } else {
      // Hide/remove info alert if present
      if (info) info.style.display = 'none';
    }

    updateSwimmerBookingState();
  }
}

function resetBookingForm() {
  if (bookingForm) {
    bookingForm.reset();
  }

  if (studentSelect) {
    studentSelect.value = '';
  }

  if (startDateInput) {
    startDateInput.value = getTodayDate();
  }

  if (endDateInput) {
    endDateInput.value = '';
  }

  dayCheckboxes.forEach(cb => {
    cb.checked = false;
  });

  if (selectedDaysInput) {
    selectedDaysInput.value = '';
  }

  if (selectedDaysPreview) {
    selectedDaysPreview.innerText = 'No days selected';
  }

  if (feeInput) {
    feeInput.value = 0;
  }

  if (pkg) {
    pkg.value = 'Single';
  }

  localStorage.removeItem('activeSwimmer');

  updateAllowedDays();
  generateTimeSlots();
}

if (swimmerAddForm && swimmerNameInput) {
  swimmerAddForm.addEventListener('submit', () => {
    localStorage.setItem('activeSwimmer', swimmerNameInput.value.trim());
    localStorage.setItem('activeTab', 'book_slot');
    localStorage.setItem('swimmerAdded', 'true');
  });
}

if (bookingForm) {
  bookingForm.addEventListener('submit', (event) => {
    const confirmBookingBtn = document.getElementById('confirmBookingBtn');
    const confirmBookingSpinner = document.getElementById('confirmBookingSpinner');
    const confirmBookingText = document.getElementById('confirmBookingText');

    // Monthly package requires exactly 2 or 3 selected class days.
    if (pkg && ['Monthly', '3_months', '6_months', '9_months', '12_months'].includes(pkg.value)) {
      const selectedCount = document.querySelectorAll('.class-day:checked').length;

      if (pkg.value === 'Monthly' && (selectedCount < 2 || selectedCount > 3)) {
        event.preventDefault();
        createToast('Monthly package requires selecting 2 or 3 class days.', 'danger', 1000);
        return;
      } else if (pkg.value !== 'Monthly' && selectedCount !== 3) {
        event.preventDefault();
        createToast('Long term packages require selecting exactly 3 class days.', 'danger', 1000);
        return;
      }
    }

    // Show loading state immediately to prevent duplicate clicks.
    if (confirmBookingBtn) {
      confirmBookingBtn.disabled = true;
    }

    if (confirmBookingSpinner) {
      confirmBookingSpinner.classList.remove('d-none');
    }

    if (confirmBookingText) {
      confirmBookingText.textContent = 'Processing...';
    }

    localStorage.setItem('activeTab', 'bookings');
    // REMOVED the setTimeout that was clearing form parameters prematurely!
  });
}

window.addEventListener('load', () => {
  restoreScrollPosition();
  sessionStorage.removeItem('dashboardScrollY');
  const swimmerAdded = localStorage.getItem('swimmerAdded');
  const urlParams = new URLSearchParams(window.location.search);
  const swimmerExists = urlParams.get('swimmer_exists');
  const bookingConflict = window.location.search.includes('booking_conflict');
  // const locationConflict = window.location.search.includes('location_conflict');
  const bookingSuccess = window.location.search.includes('booking_success');

  if (bookingSuccess) {
  createToast(
    '<i class="fa-solid fa-circle-check"></i> Booking created successfully.',
    'success',
    1000
  );

  window.history.replaceState(
    {},
    document.title,
    window.location.pathname
  );
}

  if (bookingConflict) {
    createToast(
      '<i class="fa-solid fa-triangle-exclamation"></i> Duplicate booking already exists for this swimmer.',
      'danger',
      4000
    );

    localStorage.removeItem('bookingSuccess');
    window.history.replaceState({}, document.title, window.location.pathname);
  }

  // if (locationConflict) {
  //   createToast(
  //     '<i class="fa-solid fa-triangle-exclamation"></i> Selected time slot is already booked at another location.',
  //     'danger',
  //     4000
  //   );

  //   window.history.replaceState({}, document.title, window.location.pathname);
  // }

  if (swimmerExists === 'true') {
    createToast('<i class="fa-solid fa-triangle-exclamation"></i> Swimmer already exists', 'danger', 2000);
    window.history.replaceState({}, document.title, window.location.pathname);
  }
});
  if (calendarMonthInput) {
    calendarMonthInput.addEventListener('change', renderCalendar);
  }

// Disable booking if no swimmers are available

function updateSwimmerBookingState() {
  const studentSelect = document.getElementById('studentSelect');
  const confirmBookingBtn = document.getElementById('confirmBookingBtn');

  if (!confirmBookingBtn) {
    return;
  }

  // V0040 booking page uses an INPUT, not a SELECT.
  if (studentSelect && studentSelect.tagName === 'INPUT') {
    const warning = document.getElementById('noSwimmersWarning');

    if (warning) {
      warning.remove();
    }
    
    const conflictWarning = document.getElementById('locationConflictWarning');
    const hasConflict = conflictWarning && conflictWarning.style.display === 'block';
    confirmBookingBtn.disabled = hasConflict;
    return;
  }

  if (!studentSelect) {
    return;
  }

  const hasValidOptions = Array.from(studentSelect.options || []).some(option => {
    return option.value && option.value.trim() !== '';
  });

  let warning = document.getElementById('noSwimmersWarning');

  if (!hasValidOptions) {
    // confirmBookingBtn.disabled = true;

    if (!warning) {
      warning = document.createElement('div');
      warning.id = 'noSwimmersWarning';
      warning.className = 'alert alert-warning mt-2';
      warning.textContent = 'Add a swimmer to book a slot.';
      studentSelect.parentElement.appendChild(warning);
    }
  } else {
    const conflictWarning = document.getElementById('locationConflictWarning');

    if (!conflictWarning || conflictWarning.style.display === 'none') {
      confirmBookingBtn.disabled = false;
    }

    if (warning) {
      warning.remove();
    }
  }
}



window.addEventListener('load', updateSwimmerBookingState);

// V0040.5 - Quick Action Navigation
const quickBookBtn = document.getElementById('quickBookBtn');
if (quickBookBtn) {
  quickBookBtn.addEventListener('click', () => {
    window.location.href = '/booking';
  });
}

const quickBookingsBtn = document.getElementById('quickBookingsBtn');
if (quickBookingsBtn) {
  quickBookingsBtn.addEventListener('click', () => {
    window.location.href = '/my-bookings';
  });
}

const quickPaymentsBtn = document.getElementById('quickPaymentsBtn');
if (quickPaymentsBtn) {
  quickPaymentsBtn.addEventListener('click', () => {
    window.location.href = '/payments';
  });
}

// V0042.0.2 - Open Full Calendar Navigation
const openFullCalendarBtn = document.getElementById('openFullCalendarBtn');
if (openFullCalendarBtn) {
  openFullCalendarBtn.addEventListener('click', () => {
    window.location.href = '/calendar';
  });
}


const bookingStudentInput = document.getElementById('studentSelect');

if (bookingStudentInput && bookingStudentInput.tagName === 'INPUT') {
  bookingStudentInput.addEventListener('input', updateSwimmerBookingState);
  bookingStudentInput.addEventListener('change', updateSwimmerBookingState);
  bookingStudentInput.addEventListener('keyup', updateSwimmerBookingState);
}


// --------------------------------------
// V0034.0.1 - Generic Form Loading Helper
// Used for Update Notice Board spinner.
// --------------------------------------
function enableFormLoading(formId, loadingText) {
  const form = document.getElementById(formId);

  if (!form) {
    return;
  }

  form.addEventListener('submit', function() {
    const submitButton = form.querySelector('button[type="submit"]');

    if (!submitButton || submitButton.disabled) {
      return;
    }

    submitButton.disabled = true;

    const spinner = submitButton.querySelector('.spinner-border');
    if (spinner) {
      spinner.classList.remove('d-none');
    }

    const textSpan =
      submitButton.querySelector('#updateNoticeText') ||
      submitButton.querySelector('span:last-child');

    if (textSpan) {
      textSpan.textContent = loadingText;
    } else {
      submitButton.textContent = loadingText;
    }
  });
}

// Enable loading animation for the trainer Notice Board form.
enableFormLoading('updateNoticeForm', 'Updating...');

document.addEventListener('DOMContentLoaded', () => {
    if (window.PRESELECTED_PACKAGE) {
        const pkgSelect = document.getElementById('packageSelect');
        if (pkgSelect) {
            pkgSelect.value = window.PRESELECTED_PACKAGE;
            pkgSelect.dispatchEvent(new Event('change', { bubbles: true }));
        }
    }
    if (window.renewBookingData) {
        const pkgSelect = document.getElementById('packageSelect');
        const startDateInput = document.getElementById('startDateInput');
        const endDateInput = document.getElementById('endDateInput');
        const areaInput = document.getElementById('areaInput');
        const studentSelect = document.getElementById('studentSelect');
        const emailInput = document.getElementById('emailInput');
        const personsInput = document.getElementById('personsInput');
        
        // 1. Pre-fill Package
        if (pkgSelect) {
            let targetPkg = window.renewBookingData.package;
            if (window.HAS_USED_DEMO && targetPkg === 'Demo') {
                targetPkg = 'Monthly';
            }
            pkgSelect.value = targetPkg;
            pkgSelect.dispatchEvent(new Event('change', { bubbles: true }));
        }

        // 2. Pre-fill Start Date (never allow past dates)
        if (startDateInput && window.renewBookingData.start_date) {
            const todayStr = getTodayDate();
            startDateInput.min = todayStr;
            startDateInput.value = window.renewBookingData.start_date >= todayStr
                ? window.renewBookingData.start_date
                : todayStr;
            startDateInput.dispatchEvent(new Event('change', { bubbles: true }));
        }

        // 3. Pre-fill End Date (for Custom packages)
        if (endDateInput && window.renewBookingData.end_date && window.renewBookingData.package === 'Custom') {
            endDateInput.value = window.renewBookingData.end_date;
            endDateInput.dispatchEvent(new Event('change', { bubbles: true }));
        }

        // 4. Pre-fill Location
        const locInput = document.getElementById('locationInput') || document.getElementById('areaInput');
        if (locInput && window.renewBookingData.location) {
            locInput.value = window.renewBookingData.location;
            locInput.dispatchEvent(new Event('input', { bubbles: true }));
            locInput.dispatchEvent(new Event('change', { bubbles: true }));
        }

        // 5. Pre-fill Days (Skip for Single/Demo because Start Date dictates the day)
        if (window.renewBookingData.selected_days && !['Single', 'Demo'].includes(window.renewBookingData.package)) {
            const days = window.renewBookingData.selected_days.split(',').map(d => d.trim());
            days.forEach(day => {
                const cb = document.getElementById(day.toLowerCase());
                if (cb) {
                    cb.checked = true;
                    cb.dispatchEvent(new Event('change', { bubbles: true }));
                }
            });
        }

        // 6. Pre-fill Trainer Dropdown
        if (window.renewBookingData.trainer_username) {
            const selectTrainer = () => {
                const coachSelect = document.getElementById('coachSelect');
                if (coachSelect) {
                    coachSelect.value = window.renewBookingData.trainer_username;
                    coachSelect.dispatchEvent(new Event('change', { bubbles: true }));
                } else {
                    setTimeout(selectTrainer, 100);
                }
            };
            selectTrainer();
        }

        // 7. Pre-fill Time Slot (only if still valid/upcoming)
        if (window.renewBookingData.time) {
            const selectTime = () => {
                const timeSelect = document.getElementById('timeSelect');
                if (timeSelect && timeSelect.options.length > 0) {
                    const matchOpt = [...timeSelect.options].find(
                        opt => opt.value === window.renewBookingData.time && !opt.disabled
                    );
                    if (matchOpt) {
                        timeSelect.value = window.renewBookingData.time;
                        timeSelect.dispatchEvent(new Event('change', { bubbles: true }));
                    } else {
                        const helpEl = document.getElementById('timeSlotHelp');
                        if (helpEl && startDateInput && startDateInput.value === getTodayDate()) {
                            const spanEl = helpEl.querySelector('span');
                            if (spanEl && !spanEl.textContent) {
                                spanEl.textContent = `Your previous slot (${window.renewBookingData.time}) has passed for today. Please choose another available slot or a future date.`;
                            }
                            helpEl.classList.remove('d-none');
                        }
                    }
                } else {
                    setTimeout(selectTime, 100);
                }
            };
            selectTime();
        }

        // 8. Pre-fill Swimmer Details
        if (studentSelect) {
            studentSelect.value = window.renewBookingData.student;
            studentSelect.dispatchEvent(new Event('input', { bubbles: true }));
        }
        if (emailInput) {
            emailInput.value = window.renewBookingData.email || '';
            emailInput.dispatchEvent(new Event('input', { bubbles: true }));
        }
        if (personsInput) {
            personsInput.value = window.renewBookingData.persons || 1;
            personsInput.dispatchEvent(new Event('input', { bubbles: true }));
        }
    }
});


