"""An optional, non-focusable Web UI code in the Estuary start dialog."""
import xbmcgui


class HomeDialog(xbmcgui.WindowXMLDialog):
    def onInit(self):
        try:
            self.listing = self.getControl(5100)
            self.listing.reset()
            self.listing.addItems(self.rows)
            self.getControl(401).setImage(self.image)
            self.setFocusId(5100)
            self.result = -1
        except (AttributeError, RuntimeError, TypeError):
            self.result = None
            self.close()

    def onAction(self, action):
        if action.getId() in (10, 92, 216, 247):
            self.close()

    def onClick(self, control):
        if control == 5100:
            index = self.listing.getSelectedPosition()
            if 0 <= index < len(self.rows):
                self.result = index
        elif control != 4010:
            return
        self.close()


def select(path, items, image):
    dialog = HomeDialog("XRayHome.xml", path, "Default", "1080i")
    dialog.rows, dialog.image, dialog.result = items, image, None
    dialog.doModal()
    return dialog.result
