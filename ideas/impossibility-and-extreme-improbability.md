# Impossibility and Extreme Improbability
## Query: 
Which also brings me back to the origin thesis "derivation over divination"
i.e. explicit knowledge (derivation) is more powerful than statistical knowledge
(which I jokingly term divination).
## Response:
And I think the distinction between **impossibility and extreme improbability**
provides a particularly strong mathematical argument for your thesis of
*derivation over divination*.

Consider two approaches to establishing whether a proposition is true.

### **Statistical knowledge — divination**

We observe a system repeatedly and estimate the probability of an outcome.

Suppose we conduct one million independent trials and never observe outcome
**A**.

We cannot conclude:

![False conclusion](images/false-conclusion.png)

Under appropriate statistical assumptions, we can establish an approximate 95% upper confidence bound:

![Upper Bound](images/upper-bound.png)

No finite number of unsuccessful observations establishes impossibility by itself.

### **Explicit knowledge — derivation**

Suppose instead we possess a formal knowledge model \\(K\\) and can demonstrate:

![K not in A](images/k-not-in-a.png)

We have established that **A** is impossible within the model, assuming sound inference and valid premises.

That is a fundamentally different kind of knowledge.

## **Two epistemological approaches**

| Characteristic        | Derivation                       | Divination                                              |
| --------------------- | -------------------------------- | ------------------------------------------------------- |
| Foundation            | Explicit premises                | Observations                                            |
| Mechanism             | Logical inference                | Statistical inference                                   |
| Result                | Entailment                       | Probability estimate                                    |
| Impossibility         | Can be demonstrated              | Generally cannot be established from observations alone |
| Explanation           | Traceable inference              | Statistical evidence                                    |
| Primary vulnerability | Incorrect or incomplete premises | Insufficient or unrepresentative observations           |
| Generalization        | Logical consequences of premises | Patterns inferred from evidence                         |

Neither approach escapes the problem of assumptions. An ontology can contain incorrect knowledge, just as a statistical model can be trained on misleading data.

## **Where your thesis becomes particularly interesting**

Consider the state space ![Omaga](images/omaga-1.png)of a generative AI system.

An explicit knowledge model can define an admissible subspace:

![Omaga](images/omaga-2.png)

The statistical machinery can then operate within that subspace.

Conceptual architecture: explicit knowledge constrains stochastic generation.

Rather than asking a statistical model to learn all the constraints of a domain from examples, we can supply those constraints explicitly and enforce them through appropriate reasoning and validation mechanisms.

That potentially improves data efficiency, reliability, explainability and verifiability.

It also connects your OTDD work, domain-specific knowledge graphs and Model Observatory to the information-theoretic research on your retirement reading list.

## **Refining the original thesis**

I would formulate your thesis as:

> **Where knowledge can be explicitly represented and soundly derived, statistical inference should not be required to rediscover it. Statistical inference should address what cannot yet be derived.**

This is a more defensible claim than saying explicit knowledge is universally more powerful than statistical knowledge. It recognizes the complementary strengths of both.

And it suggests a governing principle for trustworthy AI:

**Derive what is derivable. Estimate what is uncertain. Explicitly acknowledge what is unknown.**

That preserves the spirit of *derivation over divination* without diminishing the extraordinary achievements of statistical AI.