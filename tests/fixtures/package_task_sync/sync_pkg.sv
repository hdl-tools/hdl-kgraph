// #284: synchronizer tasks in a package of their own file.
package sync_pkg;
  task automatic sync2(input logic d, ref logic s1, ref logic s2);
    s2 = s1; s1 = d;
  endtask

  // Logic between the stages: no synchronizer once inlined either.
  task automatic sync2_logic(input logic d, input logic en, ref logic s1, ref logic s2);
    s2 = s1 & en; s1 = d;
  endtask

  // A timing control: never inlined, so no inline_source is kept.
  task automatic sync2_wait(input logic d, ref logic s1, ref logic s2);
    #1 s2 = s1; s1 = d;
  endtask
endpackage

// A second package with a task of the same name, for the ambiguous import.
package other_pkg;
  task automatic sync2(input logic d, ref logic s1, ref logic s2);
    s2 = s1; s1 = d;
  endtask
endpackage
