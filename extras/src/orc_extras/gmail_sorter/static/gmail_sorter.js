const GMAIL_RULES = `
<form method="dialog" class="flex flex-col gap-3">
    <div class="text-base font-semibold">How Gmail Sorter labels mail</div>
    <ul class="list-disc pl-5 flex flex-col gap-2">
        <li><b>Only new mail is labelled.</b> Inbox mail older than <code>archive_after_days</code>, counted from when it arrived, never gets a label.</li>
        <li><b>Rules</b> label unlabelled inbox mail, read or unread. The first matching sender rule wins. Old archived mail gets a rule label too, and stays archived.</li>
        <li><b>The classifier</b> labels only unread inbox mail, only with labels on its classify list, and only when it is at least 80% sure.</li>
        <li><b>Any labelled inbox mail</b> is archived once it is <code>archive_after_days</code> old, whoever labelled it. Until then a sorter label does not train the classifier.</li>
        <li><b>Remove a label to keep mail.</b> The sorter won't put it back, and unlabelled mail is never archived.</li>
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
