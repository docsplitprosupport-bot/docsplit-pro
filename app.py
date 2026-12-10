const pdfInput = document.getElementById('pdfInput');
    const dropZone = document.getElementById('dropZone');
    const fileLabel = document.getElementById('fileLabel');
    const form = document.getElementById('splitForm');
    const submitBtn = document.getElementById('submitBtn');
    const errorBox = document.getElementById('errorBox');
    const successBox = document.getElementById('successBox');

    pdfInput.addEventListener('change', () => {
      if (pdfInput.files.length > 0) {
        fileLabel.textContent = 'Selected: ' + pdfInput.files[0].name;
        errorBox.classList.add('hidden');
      }
    });

    dropZone.addEventListener('dragover', (e) => {
      e.preventDefault();
      dropZone.classList.add('border-indigo-500', 'bg-indigo-50/40');
    });

    dropZone.addEventListener('dragleave', () => {
      dropZone.classList.remove('border-indigo-500', 'bg-indigo-50/40');
    });

    dropZone.addEventListener('drop', (e) => {
      e.preventDefault();
      dropZone.classList.remove('border-indigo-500', 'bg-indigo-50/40');
      if (e.dataTransfer.files.length > 0) {
        pdfInput.files = e.dataTransfer.files;
        fileLabel.textContent = 'Selected: ' + e.dataTransfer.files[0].name;
        errorBox.classList.add('hidden');
      }
    });
