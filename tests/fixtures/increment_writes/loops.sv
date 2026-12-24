// #660: the variable of a loop is no register, also when it is a variable of
// the module: both processes step `i`, which would be a crossing each way.
module local_loop(input logic ca, cb, input logic [3:0] x, output logic [3:0] y);
  logic [3:0] s;
  always_ff @(posedge ca) for (int i = 0; i < 4; i++) s[i] <= x[i];
  always_ff @(posedge cb) for (int i = 3; i >= 0; i--) y[i] <= s[i];
endmodule

module module_loop(input logic ca, cb, input logic [3:0] x, output logic [3:0] y);
  logic [3:0] s;
  integer i, j;
  always_ff @(posedge ca) for (i = 0, j = 3; i < 4; i++, j--) s[i] <= x[j];
  always_ff @(posedge cb) for (i = 0; i < 4; ++i) y[i] <= s[i];
endmodule

module counter_in_loop(input logic ca, cb, input logic [3:0] x, output logic [3:0] y);
  logic [3:0] s;
  always_ff @(posedge ca) for (int i = 0; i < 4; i++) if (x[i]) s++;
  always_ff @(posedge cb) y <= s;
endmodule

module step_of_another(input logic ca, cb, output logic [3:0] y);
  logic [3:0] s;
  always_ff @(posedge ca) for (int i = 0; i < 4; i++, s++) y[i] <= 0;
  always_ff @(posedge cb) y <= s;
endmodule
