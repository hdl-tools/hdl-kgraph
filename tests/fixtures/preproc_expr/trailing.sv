// Code before, between and behind the directives of one line.
module sub(input logic a);
endmodule
module top(input logic a); `ifdef (A && B) sub w (.a(a)); `else sub u (.a(a)); `endif sub v (.a(a));
endmodule
