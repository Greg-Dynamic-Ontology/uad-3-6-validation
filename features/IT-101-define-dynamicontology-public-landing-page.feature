@IT-101
Feature: Present Dynamic Ontology at dynamicontology.com
  As a visitor to Dynamic Ontology
  I want to identify the organization and find a way to contact it
  So that I can make an inquiry without entering a product application

  # The experimental UAD homepage is not a source of company copy.
  # Working assumptions for review: company identity, optional approved introduction,
  # contact by email, and no product navigation. IT-99 owns application routes.
  # Use isolated site fixtures. Do not publish a page or send email from these tests.

  Background:
    Given the public website is served at "https://dynamicontology.com/"

  @IT-101R1
  Rule: Present the organization independently of its applications

    @IT-101R1S1
    Scenario: Recognize Dynamic Ontology immediately
      When a visitor opens the site root without signing in
      Then the browser title and main heading identify "Dynamic Ontology"
      And the visitor can reach the contact section without an account
      And no product onboarding or purchase is required

    @IT-101R1S2
    Scenario: Display only approved company content
      Given a company introduction has been approved for publication
      When the public page is rendered
      Then its introduction matches the approved company copy
      And the page makes no additional claims about products, customers or affiliations

    @IT-101R1S3
    Scenario: Keep a minimal page when company copy is pending
      Given no company introduction has been approved
      When the public page is rendered
      Then the company identity and contact option remain available
      And no placeholder, invented mission statement or experimental product copy appears

  @IT-101R2
  Rule: Keep the experimental UAD presentation off the public homepage

    @IT-101R2S1
    Scenario Outline: Remove product descriptions from every public representation
      When the reviewer inspects <surface> for the homepage
      Then it contains no UAD name, appraisal validation pitch or XML workflow
      And it contains no validation credit offers, product pricing or product launch status

      Examples:
        | surface                                      |
        | visible text and navigation                  |
        | page title and search description            |
        | social sharing metadata and preview images   |
        | structured data                              |
        | image alternatives and accessible labels     |

    @IT-101R2S2
    Scenario: Remove product calls to action
      When a visitor reviews the page links and forms
      Then there is no product signup, sign-in, early access, upload or checkout action
      And there are no links to application-specific pricing, terms or refund policies
      And the page does not automatically redirect to an application

    @IT-101R2S3
    Scenario: Replace the experimental entry points together
      When a visitor opens the root or the former /index.html address after publication
      Then both resolve to the same company landing page
      And a previously bookmarked pricing fragment does not reveal the former offer

  @IT-101R3
  Rule: Offer a direct company contact

    @IT-101R3S1
    Scenario: Contact Dynamic Ontology without using an application
      Given an approved public company email address is configured
      When the visitor selects "Contact"
      Then the address is visible as selectable text
      And the email link targets that same address without prefilled customer data
      And opening the link does not send a message automatically

    @IT-101R3S2
    Scenario: Avoid publishing an unconfirmed contact
      Given the public company contact is missing or unapproved
      When the release candidate is checked
      Then publication is blocked with a contact configuration error
      And no sample or private address is substituted

  @IT-101R4
  Rule: Make the public page readable and accessible

    @IT-101R4S1
    Scenario Outline: Read the company page on different screen sizes
      Given a viewport width of <width> CSS pixels
      When the visitor opens the page
      Then the company name, approved copy and contact option are readable without horizontal scrolling
      And no content overlaps or hides the contact address

      Examples:
        | width |
        | 320   |
        | 768   |
        | 1440  |

    @IT-101R4S2
    Scenario: Navigate without a mouse
      When the visitor uses only the keyboard
      Then every action is reachable in reading order with visible focus
      And the contact link can be activated without a pointer

    @IT-101R4S3
    Scenario: Identify the organization with assistive technology
      When the accessibility tree is inspected
      Then it contains a single main heading and a clearly named contact link
      And meaningful images have text alternatives and decorative images are ignored

  @IT-101R5
  Rule: Deploy the public site independently of application services on Railway

    @IT-101R5S1
    Scenario: Preserve existing application routes
      When the company page is deployed at the HTTPS root
      Then /uad and /uad-qa and their nested routes retain their IT-99 routing
      And the public page never handles authentication callbacks or payment notifications

    @IT-101R5S2
    Scenario: Keep the company page available during application downtime
      Given the application services are unavailable
      When a visitor requests the public homepage
      Then the company page returns HTTP 200 with the contact option available
      And rendering requires no application database, sign-in service or payment provider

    @IT-101R5S3
    Scenario: Keep the public page independent of customer sessions
      Given a visitor has an existing application session
      When the visitor opens the public homepage
      Then the public content is the same as for a signed-out visitor
      And the page neither reads protected account records nor changes the session
      And the response contains no customer data, credentials or session tokens
