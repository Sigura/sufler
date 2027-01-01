// The task statement every editor page shows, and the code each editor starts with.
window.TASK = "Problem 2. Given an array of integers nums and an integer k, return the length of the shortest contiguous subarray whose sum is at least k, or -1 if there is none.";
document.querySelector("#task").textContent = window.TASK;
window.code = fetch("/pages/solution.txt").then((r) => r.text());
