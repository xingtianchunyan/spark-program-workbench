"""Read-only public evidence for pre-existing notices, checked 2026-12-20.

Source for each entry is https://talk.nervos.org/t/{topic}/{floor}.
"payment" contains only the announced terms. "chain" records the result
of tracking_chain.verify for the hash and the applicant address at recipient_floor.
Digests bind the notice and the address without bundling post bodies or wallets.
This is not a list of balances. A full refresh replaces the per-topic evidence.
"""

HISTORY = {
    "10653": {
        "4": {
            "grant": ["1280", "1264822.13"],
            "digest": "016d30be716df52b599a84748232d581c281d7d1dd8ed44ce5eb1cb19c1d953e",
        },
        "7": {
            "payment": {
                "tx_hash": "0x83046938e51022ee677a2aea78161330fde8f96d1ae33e2b0024711eed7520ca",
                "part": "first",
                "amount": "252965",
                "percent": "20",
            },
            "chain": {"amount": "252965", "block": 20392621, "outputs": [0]},
            "recipient_floor": 1,
            "recipient_key": "1e0cd8a4054c2882c2dd626e727cd2ace5a71f0febe759294657efa7219d12c8",
            "digest": "540e0bdc31736673f8c2e3ce72b82d5bc8256ffc97347e0f85340278c8bad3d4",
        },
    },
    "10807": {
        "11": {
            "grant": ["520", "445205"],
            "digest": "b1add65a370a484dfc2b5355053f291cd15d6e3fc35cb40b5e0d87d846a8833d",
        },
        "13": {
            "payment": {
                "tx_hash": "0x1ad89f77bfa849bc6bffd670d3233693c567cbeaef9a5ebdef9269cee9474751",
                "part": "first",
                "percent": "20",
            },
            "chain": {"amount": "89041", "block": 20928938, "outputs": [0]},
            "recipient_floor": 12,
            "recipient_key": "2c859b54d964248442e6d012d7d90afe11eaffd755921f9bfdc8e01ed796bee0",
            "digest": "3f9696713c084ce652251121738d707c7ae9a20cc77bbb9007dbff4e48b41ec4",
        },
        "19": {
            "payment": {
                "tx_hash": "0xb2b652ec52f19c129fb8fb700cf081cdbd26da5d995468317784bdfae8aace6b",
                "part": "second",
                "amount": "55651",
            },
            "chain": {"amount": "55651", "block": 21045188, "outputs": [0]},
            "recipient_floor": 12,
            "recipient_key": "2c859b54d964248442e6d012d7d90afe11eaffd755921f9bfdc8e01ed796bee0",
            "digest": "b6c4578e6eb333d128bef1b0aa77acc306c2b4fe519b72097fed78e3d94d0737",
        },
        "22": {
            "payment": {
                "tx_hash": "0xb4802fd6435f42fe2a283642b6254a354390eaa2146ca80bd5e31a044f8c9437",
                "part": "supplement",
                "amount": "25685",
            },
            "chain": {"amount": "25685", "block": 21054779, "outputs": [0]},
            "recipient_floor": 12,
            "recipient_key": "2c859b54d964248442e6d012d7d90afe11eaffd755921f9bfdc8e01ed796bee0",
            "digest": "c0aff091565834f8cc2a822e212050457e5b14467927b11615a3d84d6aefbc06",
        },
    },
    "10997": {
        "2": {
            "grant": ["1000", "679348"],
            "digest": "ec77ca31222b0958c41369f5243ddab6aae77d4403d8d86916ece21d2d3d83e8",
        },
        "4": {
            "payment": {
                "tx_hash": "0x59ced3a26fd899d7fbcd9351cd92a73e0d76d9cebbb9360165312dcaee96e6d2",
                "part": "first",
                "amount": "135870",
                "percent": "20",
            },
            "chain": {"amount": "135870", "block": 20782626, "outputs": [0]},
            "recipient_floor": 3,
            "recipient_key": "e279a09c7ff33518462a84eea2a05528b75b7e9810c45680cdbe33ef159d1af8",
            "digest": "724ae9b3ad68b7adea24c23c54bfb5613eb20960f8d2910c678b1ae193f57dd4",
        },
        "6": {
            "payment": {
                "tx_hash": "0xac98590ce7cc48aea9412a62360e45253ea7ed8ea69246e0ee64dc29983c106b",
                "part": "second",
                "amount": "33968",
            },
            "chain": {"amount": "33968", "block": 20847231, "outputs": [0]},
            "recipient_floor": 3,
            "recipient_key": "e279a09c7ff33518462a84eea2a05528b75b7e9810c45680cdbe33ef159d1af8",
            "digest": "fd8b12d2bf1e4e8a4ce5c3739758de16bdf658cf7727a2d535a7ddd7a09a7abe",
        },
    },
    "11041": {
        "4": {
            "grant": ["680", "580700"],
            "digest": "012fd9d5ccfe0d0c4db4816944d1e2c70c5043f7eb7acc8ba923b972a439ba59",
        },
        "6": {
            "payment": {
                "tx_hash": "0xad6faed70a9c97c21103991142ddc86fd26f60e671ec906ec326b0d0867b8c4c",
                "part": "first",
                "amount": "116140",
                "percent": "20",
            },
            "chain": {"amount": "116140", "block": 20937777, "outputs": [0]},
            "recipient_floor": 5,
            "recipient_key": "ddb3296119316113d51a537f7ec2a18781766af8e5b9d088a379e52c1e1cd6d3",
            "digest": "3039f3f26f403a4596e0c09861258e1913b70a6040773487bb4cf9a31a18a1fb",
        },
        "16": {
            "payment": {
                "tx_hash": "0xffae6bbe002af2be79570ed4aabf3a7110ce217047ae9b7022c19987144bc940",
                "part": "second",
                "percent": "40",
            },
            "chain": {"amount": "232280", "block": 21178039, "outputs": [0]},
            "recipient_floor": 5,
            "recipient_key": "ddb3296119316113d51a537f7ec2a18781766af8e5b9d088a379e52c1e1cd6d3",
            "digest": "be6288385ab3caac41b74bf45b41024f553c3ec1ed754928475812e0102ef0d5",
        },
    },
    "11218": {
        "11": {
            "grant": ["500", "384615"],
            "digest": "a50589e2b4a10cda844f233f644e550411033cc70206985a16d6277719e2ef1e",
        },
        "13": {
            "payment": {
                "tx_hash": "0x3a2d4c1df3ad8935514f164d9ac60ba9ec2182a7e3a0ac4488947e736b1a89a4",
                "part": "first",
                "amount": "76923",
                "percent": "20",
            },
            "chain": {"amount": "76923", "block": 21291578, "outputs": [0]},
            "recipient_floor": 12,
            "recipient_key": "1e3d84a536a7e2d3ece88716c7e40ced9722fb9ad60eb873d8e0c8906a83a7fb",
            "digest": "740cd0b5cb0db0d22a773dd8e4ab4217d9b9e32010221a9d5963bae95be50442",
        },
    },
    "11308": {
        "9": {
            "grant": ["580", "645160"],
            "digest": "b65a7690a04c6d84d86c927b16cc8e0644a28c037fb2bd8354d53ef6c68d8754",
        },
        "16": {
            "payment": {
                "tx_hash": "0xc2d2b4129cf5bf5ac0195b51ee9cb53dc0f85b66aad6d5c02bf8395ac59447d3",
                "part": "first",
                "amount": "129032",
                "percent": "20",
            },
            "chain": {"amount": "129032", "block": 21223289, "outputs": [0]},
            "recipient_floor": 14,
            "recipient_key": "f68de82316328ef3647c60d2fa8fcd58ce2f63713cecef493d056ee841e8e3ef",
            "digest": "7128059e5ee420d0842b3b8b310ccd9ed151a8f1b2b3beb8f6bf0323a08befb1",
        },
    },
    "11396": {
        "6": {
            "grant": ["400", "307692"],
            "digest": "664bd8988e6dce078dd7811ab8c7b2621e096190566ff5c12ff5a8c38cf35318",
        },
        "9": {
            "payment": {
                "tx_hash": "0xa9a2cfd389bc2ec9dbd700bf794ce15dacca8cf4fdcf63f0b59408f292cd56ef",
                "part": "first",
                "amount": "61538.4",
                "percent": "20",
            },
            "chain": {"amount": "61538.4", "block": 21291596, "outputs": [0]},
            "recipient_floor": 7,
            "recipient_key": "f3277e6099d38fe6d1ec59372255d55acf44b23a720ce6c3fd27683f33e9f7b5",
            "digest": "e0832a5336b94da8a01b9028f5daf97a61f0607e616b65da0b4097488cc2a63e",
        },
    },
    "11421": {
        "3": {
            "grant": ["500", "384615"],
            "digest": "e242c835d7aefe361110a33e898ca7d0758f83d0bb272c4c2db72a4fcc2c1df8",
        },
        "5": {
            "payment": {
                "tx_hash": "0x5faee41ff7ae7c50b9044fc295887b94f1d927020841f467e8c2065fb5ac6ec1",
                "part": "first",
                "amount": "76923",
                "percent": "20",
            },
            "chain": {"amount": "76923", "block": 21291589, "outputs": [0]},
            "recipient_floor": 4,
            "recipient_key": "8deb456e0de24dcbf4a72709e1e73b4b0bd84f2d0d4921748b03057679594857",
            "digest": "e6b2f1e45544dfb680c3d20cbbe12bdff0c72cc1bc57685ef2bf3a7eb335bf2b",
        },
    },
    "11446": {
        "3": {
            "grant": ["400", "307692"],
            "digest": "bee78fc1fd1a45970be4304f4cef03c864d52967e8354c303c492f19b2d92f4b",
        },
        "5": {
            "payment": {
                "tx_hash": "0x15b4cabfc25e49c397582660d47acb68bcc2752550942f1b9b7708933bdd2be3",
                "part": "first",
                "amount": "61538.4",
                "percent": "20",
            },
            "chain": {"amount": "61538.4", "block": 21291595, "outputs": [0]},
            "recipient_floor": 4,
            "recipient_key": "e16804605638f7b6e0956461dc1357b304369418f090d73b42d8284a63debadb",
            "digest": "4e1166442b7cb44a8f315f92988e94cf8a6ce6febeec1c8b2db82c3fc1f02936",
        },
    },
}
