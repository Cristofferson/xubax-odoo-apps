/**
 * XUBAX - The seller's full screen picture, alive: breathes, sways and moves its lips while it speaks.
 */
import { Component, onMounted, onWillUnmount, onWillUpdateProps, signal, t, useProps } from "@odoo/owl";
import { XbTalkingFace } from "@xb_self_order_assistant/app/talk";

export class XbVaFace extends Component {
    static template = "xb_self_order_assistant.Face";
    props = useProps({ src: t.string(), mouth: t.any().optional(), speaking: t.boolean() });

    setup() {
        this.canvas = signal.ref();
        onMounted(async () => {
            this.face = new XbTalkingFace(this.canvas(), { mouth: this.props.mouth || false });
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
