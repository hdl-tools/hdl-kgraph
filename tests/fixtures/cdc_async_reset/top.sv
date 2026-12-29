// #820: a net read only as an asynchronous reset is no CDC data crossing.
module top(input clka, input clkb, input rst_in_n, input d, output reg q);
  reg rst_a_n;
  always @(posedge clka or negedge rst_in_n)
    if (!rst_in_n) rst_a_n <= 1'b0; else rst_a_n <= 1'b1;
  always @(posedge clkb or negedge rst_a_n)
    if (!rst_a_n) q <= 1'b0; else q <= d;
endmodule

// The reset net is also data of the same process: still a crossing.
module also_data(input clka, input clkb, input rst_in_n, output reg q);
  reg rst_a_n;
  always @(posedge clka or negedge rst_in_n)
    if (!rst_in_n) rst_a_n <= 1'b0; else rst_a_n <= 1'b1;
  always @(posedge clkb or negedge rst_a_n)
    if (!rst_a_n) q <= 1'b0; else q <= rst_a_n;
endmodule

// Tested again in another condition of the process: a condition on its own
// reset is reset logic, not data (#622), so no crossing either.
module also_cond(input clka, input clkb, input rst_in_n, input d, output reg q);
  reg rst_a_n;
  always @(posedge clka or negedge rst_in_n)
    if (!rst_in_n) rst_a_n <= 1'b0; else rst_a_n <= 1'b1;
  always @(posedge clkb or negedge rst_a_n)
    if (!rst_a_n) q <= 1'b0; else if (rst_a_n) q <= d;
endmodule

// A synchronous reset is a data read of the clock: still a crossing.
module sync_reset(input clka, input clkb, input rst_in_n, input d, output reg q);
  reg rst_a_n;
  always @(posedge clka or negedge rst_in_n)
    if (!rst_in_n) rst_a_n <= 1'b0; else rst_a_n <= 1'b1;
  always @(posedge clkb)
    if (!rst_a_n) q <= 1'b0; else q <= d;
endmodule
