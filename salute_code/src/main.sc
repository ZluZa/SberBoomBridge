theme: /
    state: Start
        q!: $regex</start>
        q!: * домашний мост *
        a: Голосовой мост сейчас отключён. || auto_listening = false

    state: Fallback
        event!: noMatch
        a: Голосовой мост сейчас отключён. || auto_listening = false
