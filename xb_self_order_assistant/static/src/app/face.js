/**
 * XUBAX - The seller's full screen picture, alive: breathes, sways and moves its lips while it speaks.
 */
import { Component, onMounted, onWillUnmount, onWillUpdateProps, useRef } from "@odoo/owl";
import { XbTalkingFace } from "@xb_self_order_assistant/app/talk";

export class XbVaFace extends Component {
    static template = "xb_self_order_assistant.Face";
    static props = { src: String, mouth: { optional: true }, speaking: Boolean };

    setup() {
        this.canvas = useRef("canvas");
        onMounted(async () => {
            this.face = new XbTalkingFace(this.canvas.el, { mouth: this.props.mouth || false });
            this.face.setSpeaking(this.props.speaking);
            this.face.start();
            await this.face.load(this.props.src);
        });
        onWillUpdateProps((next) => {
            if (!this.face) {
                return;
            }
            this.face.setSpeaking(next.speaking);
            if (next.src !== this.props.src) {
                this.face.load(next.src);
            }
        });
        onWillUnmount(() => this.face && this.face.stop());
    }
}
