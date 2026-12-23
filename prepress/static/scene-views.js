/* „Pobierz obraz (PNG)": the dressed scene from fixed angles, composed into ONE picture with a caption
   per view and a footer naming the product. One copy for the flag scene (model3d.html) and the GLB
   viewer (model3d_glb.html); each scene only says how to aim its camera and how to render. */

/* One view's size in the picture, whatever the size of the frame on screen: a 370 px side frame used to
   give a 370 px picture (Shyeline 2026-12-23). */
export const WIDE_TILE = [2000, 1500];
const LAYOUT_WIDTH = 1200;                          // captions and footer are laid out at this width, then scaled
const FOOTER_PX = 72;
const MARGIN_PX = 20;
const NOTICE = 'Wizualizacja poglądowa';

/** The views a product is shown from, as [yaw in degrees round from its front, caption]. All-round
    products — every inflatable and pouf, the templates of kind 'sheet' — from four sides; a product
    wearing a back print front and back; anything else one three-quarter view. */
export function viewsFor(kind, hasBack) {
    if (kind === 'sheet') return [[0, 'Przód'], [90, 'Prawa strona'], [180, 'Tył'], [270, 'Lewa strona']];
    if (hasBack) return [[20, 'Przód'], [200, 'Tył']];
    return [[35, '']];
}

/** Render every view at `tile` pixels, compose them and download `<name>.png`. `aim(yaw, aspect)` puts the
    camera; `render()` draws the scene once. The camera, the orbit controls' target and the canvas size are
    put back afterwards. */
export function downloadViews({ renderer, camera, controls, views, aim, render, name, size, tile = WIDE_TILE }) {
    const canvas = renderer.domElement;
    const pixelRatio = renderer.getPixelRatio(), aspect = camera.aspect;
    const shownWidth = canvas.width / pixelRatio, shownHeight = canvas.height / pixelRatio;
    const position = camera.position.clone(), quaternion = camera.quaternion.clone();
    const target = controls.target.clone();
    let picture;
    try {
        renderer.setPixelRatio(1);
        renderer.setSize(tile[0], tile[1], false);  // false: the frame on screen keeps its CSS size
        camera.aspect = tile[0] / tile[1];
        camera.updateProjectionMatrix();
        picture = composeViews(canvas, views, aim, render, [name, size].filter(Boolean).join(' · '));
    } finally {
        camera.position.copy(position);
        camera.quaternion.copy(quaternion);
        controls.target.copy(target);
        camera.aspect = aspect;
        camera.updateProjectionMatrix();
        renderer.setPixelRatio(pixelRatio);
        renderer.setSize(shownWidth, shownHeight, false);
        render();
    }
    picture.toBlob((blob) => {
        const link = document.createElement('a');
        link.href = URL.createObjectURL(blob);
        link.download = `${name.replace(/[\\/:*?"<>|]+/g, '-')}.png`;
        link.click();
        setTimeout(() => URL.revokeObjectURL(link.href), 1000);
    }, 'image/png');
}

function composeViews(canvas, views, aim, render, label) {
    const tileWidth = canvas.width, tileHeight = canvas.height;
    const columns = views.length > 1 ? 2 : 1;
    const picture = document.createElement('canvas');
    picture.width = tileWidth * columns;
    const scale = picture.width / LAYOUT_WIDTH;
    picture.height = tileHeight * Math.ceil(views.length / columns) + Math.round(FOOTER_PX * scale);
    const context = picture.getContext('2d');
    context.fillStyle = '#ffffff';                  // the renderer is transparent: a PNG needs a ground
    context.fillRect(0, 0, picture.width, picture.height);
    views.forEach(([yaw, caption], index) => {
        const x = (index % columns) * tileWidth, y = Math.floor(index / columns) * tileHeight;
        aim(yaw, tileWidth / tileHeight);
        render();
        // In the same tick as the render: the WebGL buffer is still there without preserveDrawingBuffer.
        context.drawImage(canvas, x, y, tileWidth, tileHeight);
        if (caption) {
            context.save();
            context.scale(scale, scale);
            drawCaption(context, caption, x / scale + MARGIN_PX, y / scale + MARGIN_PX);
            context.restore();
        }
    });
    context.scale(scale, scale);
    drawFooter(context, label, LAYOUT_WIDTH, picture.height / scale);
    return picture;
}

function drawCaption(context, caption, x, y) {
    context.font = '600 28px system-ui, sans-serif';
    const width = context.measureText(caption).width;
    context.fillStyle = 'rgba(255, 255, 255, 0.88)';
    context.fillRect(x, y, width + 24, 44);
    context.fillStyle = '#1d2025';
    context.textBaseline = 'middle';
    context.fillText(caption, x + 12, y + 22);
}

function drawFooter(context, label, width, height) {
    const middle = height - FOOTER_PX / 2;
    context.fillStyle = '#f1f2f4';
    context.fillRect(0, height - FOOTER_PX, width, FOOTER_PX);
    context.textBaseline = 'middle';
    context.font = '400 22px system-ui, sans-serif';
    const noticeWidth = context.measureText(NOTICE).width;
    context.fillStyle = '#5b606a';
    context.textAlign = 'right';
    context.fillText(NOTICE, width - MARGIN_PX, middle);
    // The name shrinks to the room the notice leaves, rather than running under it.
    const room = width - noticeWidth - 3 * MARGIN_PX;
    let fontPx = 26;
    context.font = `600 ${fontPx}px system-ui, sans-serif`;
    while (fontPx > 12 && context.measureText(label).width > room) {
        fontPx -= 1;
        context.font = `600 ${fontPx}px system-ui, sans-serif`;
    }
    context.fillStyle = '#1d2025';
    context.textAlign = 'left';
    context.fillText(label, MARGIN_PX, middle, room);
}
