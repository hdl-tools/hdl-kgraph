// Variables that belong to no module (#573): each is one net for the whole design.
package pk;
  logic       v;
  logic [7:0] w;
  logic       clk, rst_n;
  localparam int K = 2;
  const logic C = 1;
  typedef enum logic {IDLE, BUSY} state_t;
  function automatic logic flip(input logic x);
    return ~x;
  endfunction
endpackage

// Hands on what it imports of the other one.
package outer;
  import pk::*;
  export pk::*;
endpackage
