const GMAIL_RULES = `
<form method="dialog" class="flex flex-col gap-3">
    <div class="text-base font-semibold">How Gmail Sorter labels mail</div>
    <ul class="list-disc pl-5 flex flex-col gap-2">
        <li><b>Rules</b> label any unlabelled inbox mail, read or unread. The first matching sender rule wins. Old archived mail gets a rule label too, and stays archived.</li>
        <li><b>The classifier</b> labels only unread inbox mail, only with labels on its classify list, and only when it is at least 80% sure.</li>
        <li><b>Labelled inbox mail</b> stays in the inbox for <code>archive_after_days</code>, then is archived. Until then it does not train the classifier.</li>
        <li><b>Your labels win.</b> Mail you labelled, or whose label you removed or changed, is never touched.</li>
    </ul>
    <div class="flex justify-end">
        <button class="orc-btn" value="ok">OK</button>
    </div>
</form>`;

function gmailRulesDialog() {
    let dialog = document.getElementById("orc-gmail-dialog");
    if (!dialog) {
        dialog = document.createElement("dialog");
        dialog.id = "orc-gmail-dialog";
        dialog.className = "orc-dialog w-96";
        dialog.innerHTML = GMAIL_RULES;
        document.body.append(dialog);
    }
    return dialog;
}

orc.hooks.register({
    async onPress(buttonName) {
        if (buttonName !== "Gmail Sorter") return true;
        gmailRulesDialog().showModal();
        return false;
    },
});
