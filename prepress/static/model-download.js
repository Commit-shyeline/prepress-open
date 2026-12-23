/* „Pobierz model 3D (.glb)": the scene in `frame` bakes the dressed product (exportGlb in model3d.html and
   model3d_glb.html) and posts the bytes back; this names and saves the file. One copy for the check page and
   the templates page. */
window.PrepressModelDownload = function (frame, button, name, onError) {
    const label = button.textContent;
    button.disabled = true;
    button.textContent = 'Przygotowujemy model…';
    const finish = () => {
        window.removeEventListener('message', onExported);
        frame.removeEventListener('load', finish);
        button.disabled = false;
        button.textContent = label;
    };
    const onExported = (event) => {
        if (event.source !== frame.contentWindow || event.origin !== window.location.origin
            || !event.data || !event.data.exported) return;
        finish();
        const { glb, error } = event.data.exported;
        if (!glb) return onError('Nie udało się przygotować modelu 3D: ' + (error || ''));
        const url = URL.createObjectURL(glb);
        const saver = document.createElement('a');
        saver.href = url;
        saver.download = `${name.replace(/\.(pdf|tiff?|png|jpe?g)$/i, '')}-3d.glb`;
        document.body.appendChild(saver); saver.click(); saver.remove();
        setTimeout(() => URL.revokeObjectURL(url), 4000);
    };
    window.addEventListener('message', onExported);
    frame.addEventListener('load', finish);         // another product was opened: that answer never comes
    frame.contentWindow.postMessage({ export: 'glb' }, window.location.origin);
};
