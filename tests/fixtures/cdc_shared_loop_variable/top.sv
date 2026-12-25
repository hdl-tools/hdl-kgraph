// #750: a variable of the module that the loops of several processes share. A loop sets it
// before the process reads it, so no value of the other clock is in it.
module two_loops(input logic ca, cb, input logic [3:0] d, output logic [1:0] o, p);
  integer i;
  always @(posedge ca) for (i = 0; i < 2; i = i + 1) p[i] <= d[i];
  always @(posedge cb) for (i = 0; i < 2; i = i + 1) o[i] <= d[i+2];
endmodule

// The bits of `q` do cross, through two flops each.
module synchronizer(input logic ca, cb, input logic [3:0] d, output logic [3:0] o);
  integer i;
  logic [3:0] q, s;
  always @(posedge ca) for (i = 0; i < 4; i = i + 1) q[i] <= d[i];
  always @(posedge cb) for (i = 0; i < 4; i = i + 1) begin s[i] <= q[i]; o[i] <= s[i]; end
endmodule

// The process on `cb` has no loop: it reads what the one on `ca` left in `i`.
module read_elsewhere(input logic ca, cb, input logic [3:0] d, output logic [3:0] o,
                      output integer z);
  integer i;
  always @(posedge ca) for (i = 0; i < 4; i++) o[i] <= d[i];
  always @(posedge cb) z <= i;
endmodule

module in_subroutines(input logic ca, cb, input logic [3:0] d, output logic [3:0] o, p);
  integer i;
  function [3:0] turned(input [3:0] v);
    for (i = 0; i < 4; i = i + 1) turned[i] = v[3-i];
  endfunction
  task clear; for (i = 0; i < 4; i = i + 1) p[i] <= 0; endtask
  always @(posedge ca) o <= turned(d);
  always @(posedge cb) clear;
endmodule
